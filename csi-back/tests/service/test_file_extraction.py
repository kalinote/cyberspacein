"""文件扫描的纯逻辑测试，无需数据库或外部连接。"""

from io import BytesIO
from random import Random
import wave

import pytest
from PIL import Image
from pydantic import ValidationError
from pypdf import PdfWriter

from app.core.config import settings
from app.schemas.files import FileQuery
from app.service.files.catalog import association, object_fields
from app.service.files.extract import source_layers
from app.service.files.plans import Plan
from app.service.files.policy import FileSettings, Policy
from app.service.files.probe import media_metadata
from app.service.files.storage import range_spec


@pytest.fixture
def policy(monkeypatch):
    """使用独立示例存储，避免使用开发配置中的真实地址。"""
    monkeypatch.setattr(settings, "COS_ENDPOINT", "https://files.example.test")
    monkeypatch.setattr(settings, "COS_BUCKET_NAME", "old")
    return Policy.from_config(FileSettings(_env_file=None, url_bases="https://cdn.example.test/base"))


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://files.example.test/old/logo/abc.png", ("managed", "logo/abc.png", "")),
        (
            "https://old.files.example.test/logo/a%20b+C%2520.png?versionId=abc",
            ("managed", "logo/a b+C%20.png", "abc"),
        ),
        ("https://cdn.example.test/base/logo/a%2Bb?X-Amz-Signature=secret", ("managed", "logo/a+b", "")),
        ("https://cdn.example.test/base/logo/a?transform=other", ("unresolved", "", "")),
        ("https://old.files.example.test/analysis/private/a", ("unresolved", "", "")),
        ("https://files.example.test/other/logo/123", ("unresolved", "", "")),
        ("https://cdn.example.test/base/logo/%2E%2E/example", ("unresolved", "", "")),
        ("https://cdn.example.test/base/logo/%ff", ("unresolved", "", "")),
        ("https://cdn.example.test.evil/base/logo/a", ("external", "", "")),
        ("https://a:b@files.example.test/old/logo/a", ("unresolved", "", "")),
        ("/images/cover.png", ("external", "", "")),
        ("javascript:bad", ("unresolved", "", "")),
    ],
)
def test_trusted_addresses(policy, raw, expected):
    assert policy.resolve(raw, base="https://origin.example.test/foo") == expected


def test_double_scheme_requires_exact_historical_binding(policy):
    """协议头重复的旧桶只按显式基址恢复，不放宽其他主机或改写正文。"""
    old = "http://http://store.example.test:9000/old"
    key = f"content_resource/{'a' * 64}.jpg"
    raw = f"{old}/{key}"
    row = {"url": "https://forum.example.test/a", "safe_raw_content": f'<img src="{raw}">'}
    before = source_layers("forum", "a", row, policy=policy)[0]
    mapped = Policy.from_config(policy.config.model_copy(update={"url_bases": old}))
    after = source_layers("forum", "a", row, policy=mapped)[0]
    assert before.entries[0]["archive_status"] == "external"
    assert after.entries[0]["archive_status"] == "archived" and after.entries[0]["key"] == key
    assert before.version == after.version and before.set_id != after.set_id
    assert row["safe_raw_content"] == f'<img src="{raw}">'
    for changed in (
        raw.replace("store.", "other."), raw.replace(":9000", ":9001"),
        raw.replace("/old/", "/old2/"), raw.replace("content_resource/", "analysis/private/"),
        raw + "?resize=1", raw.replace("http://http://", "http://"),
    ):
        assert mapped.resolve(changed)[0] != "managed"


def test_html_positions_and_revisions(policy):
    url = "https://cdn.example.test/base/content_resource/a.jpg"
    row = {
        "safe_raw_content": f"""
        <img src="{url}"><img data-src="{url}" src="data:image/gif;base64,AA==">
        <video poster="{url}"><source src="/v.mp4"></video><img>
        <picture><source srcset="data:image/png;base64,AA== 1x, {url} 2x"></picture>
        <audio src="/a.ogg"></audio><div style="background:url({url})"></div>
        <svg><image xlink:href="{url}"></image></svg><a href="/not-file">普通链接</a>
    """,
        "url": "https://example.test",
        "cover_image": url,
        "snapshot": url,
        "screenshot": url,
    }
    html, cover, capture = source_layers("article", "a", row, policy=policy)
    assert len(html.entries) == 10
    assert html.folded == 1 and len(cover.entries) == 1 and len(capture.entries) == 2
    assert sum(entry["key"] == "content_resource/a.jpg" for entry in html.entries) == 6
    assert html.entries[4]["error"] == "missing_location"
    assert html.entries[5]["source"]["size"] == 1
    before = html.set_id
    row.update(update_at="new", highlight=True, data_version=123, clean_content_vector=[1])
    assert before == source_layers("article", "a", row, policy=policy)[0].set_id
    row.update(safe_raw_content="")
    current = source_layers("article", "a", row, policy=policy)
    assert before != current[0].set_id and cover.set_id == current[1].set_id
    (edit,) = source_layers("edit", "article:a", {"version": "1", "content": "修订稿"}, policy=policy)
    assert edit.name == "edited_html" and edit.key != html.key and not edit.entries
    assert "data:image" not in repr(html.entries)


def test_lazy_sources_and_video_poster(policy):
    url = "https://cdn.example.test/base/content_resource/a.jpg"
    html, *_ = source_layers(
        "article",
        "a",
        {
            "safe_raw_content": f"""
        <img data-lazyload="{url}" src="https://files.example.test/old/content_resource/a.jpg?v=2">
        <img data-lazyload="https://other.test/image"><img data-alt="缺少图片">
        <video data-poster="{url}"><source src="https://other.test/video"></video>
        <audio><source src="https://other.test/audio"></audio>
    """
        },
        policy=policy,
    )
    assert html.folded == 1
    assert [i["archive_status"] for i in html.entries] == [
        "archived",
        "external",
        "unresolved",
        "archived",
        "external",
        "external",
    ]
    assert html.entries[0]["slot"] == "img[0].data-lazyload"
    assert html.entries[2]["error"] == "missing_location"
    assert html.entries[3]["group_key"] == html.entries[4]["group_key"] == "video[0]"
    assert not html.entries[-1]["group_key"]


def test_structured_media_and_conflict(policy):
    sha = "a" * 64
    key = f"media_resource/aa/{sha}"
    url = "https://files.example.test/old/" + key
    data = {
        "media_resources": [
            {
                "storage_key": key,
                "stored_url": url,
                "media_id": "g",
                "size": 4,
                "role": "content",
                "source_url": "https://old.example.test/old.mp4?token=private",
                "sha256": sha,
            },
            {"storage_key": key, "stored_url": url + "bad", "media_id": "g", "role": "poster"},
            {"status": "failed", "source_url": "https://other.example.test/a"},
        ],
        "files_urls": [url],
    }
    layer = source_layers("post", "p", data, policy=policy)[0]
    ok, conflict, failed = layer.entries
    assert ok["group_key"] == conflict["group_key"] == "g"
    assert conflict["error"] == "locator_conflict" and not conflict["key"]
    assert failed["archive_status"] == "failed" and "private" not in repr(ok)
    doc = object_fields(policy, {"Key": key, "Size": 4, "ETag": '"multi-part-2"'})
    assert doc["verification_status"] == "unverified" and doc["sha256_candidate"] == sha
    assert association(ok, {"_id": "good", **doc}) == ("good", "")
    assert association(ok, {**doc, "size": 5}) == (None, "size_mismatch")
    assert association(ok, {**doc, "sha256": "b" * 64}) == (None, "digest_mismatch")
    assert source_layers("post", "p", {**data, "media_resources": []}, policy=policy)[0].entries == []
    assert len(source_layers("post", "p", {"files_urls": [url]}, policy=policy)[0].entries) == 1
    with pytest.raises(ValueError):
        source_layers("post", "p", {"media_resources": "broken"}, policy=policy)


def test_additional_owners_and_private_policy(policy):
    url = "https://cdn.example.test/base/logo/a.png"
    forum = source_layers(
        "forum",
        "p",
        {
            "safe_raw_content": f'<img src="{url}">',
            "files_urls": [url, {"role": "attachment", "url": url}],
        },
        policy=policy,
    )
    assert len(forum[1].entries) == 1 and forum[1].folded == 1
    wiki = {
        "revision": 1,
        "content_tree": {
            "content": f"![示例]({url}) [站点](https://example.test)",
            "children": [{"infobox": {"image": url}, "content": "[文件](https://example.test/test.pdf)"}],
        },
    }
    assert len(source_layers("wiki", "w", wiki, policy=policy)[0].entries) == 3
    (revision,) = source_layers(
        "wiki_revision", "rev", {"wiki_id": "w", "revision": 1, "snapshot": wiki}, policy=policy
    )
    assert revision.owner == "w" and revision.name == "wiki_revision:1"
    (message,) = source_layers(
        "message", "m", {"media_resources": [{"media_id": "1", "type": "voice"}, {"type": "link"}]}, policy=policy
    )
    assert [i["archive_status"] for i in message.entries] == ["metadata_only"]
    (private,) = source_layers(
        "analysis_artifact", "x", {"key": "analysis/private/x", "bytes": 512}, policy=policy
    )
    assert private.entries[0]["archive_status"] == "restricted" and not private.entries[0]["key"]
    with pytest.raises(ValueError):
        Policy.from_config(FileSettings(_env_file=None, prefixes="analysis/private/"))


@pytest.mark.parametrize(
    "invalid",
    [
        {"command": "inventory"},
        {"command": "references"},
        {"command": "references", "scope": "auth_users"},
        {"command": "references", "scope": "post", "start": "2026-03-02"},
        {"command": "verify", "prefix": "logo/", "tier": "sha256"},
        {"command": "repair", "scope": "forum"},
        {"command": "revert-catalog"},
        {"command": "reconcile", "scope": "objects"},
        {"command": "references", "scope": "article", "start": "2026-01-01", "end": "2026-01-02T00:00:00Z"},
    ],
)
def test_scope_validation(invalid):
    with pytest.raises(ValidationError):
        Plan(**invalid)
    with pytest.raises(ValidationError):
        FileQuery(**{"$where": "ignored"})


@pytest.mark.parametrize(("mode", "lossless", "kind"), [
    ("RGB", False, b"VP8 "),
    ("RGB", True, b"VP8L"),
    ("RGBA", False, b"VP8X"),
])
def test_webp_dimensions_from_partial_header(mode, lossless, kind):
    """三种 WebP 首块均取实际编码结果验证，只记录尺寸并拒绝残缺或冲突的头。"""
    stream = BytesIO()
    image = Image.frombytes(mode, (109, 83), Random(115).randbytes(109 * 83 * len(mode)))
    image.save(stream, "WEBP", lossless=lossless)
    data = stream.getvalue()
    assert data[12:16] == kind and len(data) > 64
    assert media_metadata("image/webp", data[:64], b"", len(data)) == {"width": 109, "height": 83}
    assert not media_metadata("image/webp", data[:25], b"", len(data))
    assert not media_metadata("image/webp", data[:64], b"", len(data) + 1)
    damaged = bytearray(data[:64])
    damaged[16:20] = bytes(4)
    assert not media_metadata("image/webp", bytes(damaged), b"", len(data))
    damaged[:] = data[:64]
    if kind == b"VP8X":
        damaged[24:30] = b"\xff" * 6
    elif kind == b"VP8L":
        damaged[24] |= 0x80
    else:
        damaged[23] = 0
    assert not media_metadata("image/webp", bytes(damaged), b"", len(data))


def test_bounded_media_probes():
    """技术字段仅来自经过边界检查的样本，不把音视频正文当作文件头。"""
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\x00" * 4000)
    assert media_metadata("audio/wav", output.getvalue(), b"", len(output.getvalue())) == {
        "duration_ms": 250,
        "channels": 1,
        "sample_rate": 8000,
    }
    doc = PdfWriter()
    doc.add_blank_page(width=200, height=240)
    doc.add_blank_page(width=200, height=240)
    output = BytesIO()
    doc.write(output)
    pdf = output.getvalue()
    assert media_metadata("application/pdf", pdf, b"", len(pdf)) == {"pages": 2}
    assert not media_metadata("application/pdf", pdf[:100], b"", len(pdf))

    def box(kind, payload):
        """构造标准长短可控的容器盒。"""
        return (8 + len(payload)).to_bytes(4) + kind + payload

    album = box(b"mvhd", b"\x00" * 12 + (1000).to_bytes(4) + (4200).to_bytes(4))
    dimensions = (320 << 16).to_bytes(4) + (240 << 16).to_bytes(4)
    track = box(b"tkhd", b"\x00" * 76 + dimensions)
    track += box(b"mdia", box(b"hdlr", b"\x00" * 8 + b"vide"))
    movie = box(b"moov", album + box(b"trak", track))
    data = box(b"mdat", b"hidden" * 120)
    meta = media_metadata("video/mp4", data[:40], movie, len(data) + len(movie))
    assert meta == {"width": 320, "height": 240, "duration_ms": 4200}
    assert not media_metadata("video/mp4", b"\xff" * 32 + movie, b"", 32 + len(movie))
    assert not media_metadata("video/mp4", box(b"mdat", movie), b"", 8 + len(movie))


@pytest.mark.parametrize("marker", [b"Info", b"Xing"])
def test_mp3_two_frame_probe_and_bounded_duration(marker):
    """只从连续的音频帧和与文件长度相符的帧数索引读技术字段。"""
    prefix = b"ID3\x04\x00\x00\x00\x00\x01\x00" + b"Xing" * 32
    first = bytearray(b"\xff\xfb\x90\x64" + bytes(413))
    second = b"\xff\xfb\xa2\x64" + bytes(519)
    frames = 1000
    volume = len(first) + len(second) * frames
    first[36:52] = marker + (3).to_bytes(4) + frames.to_bytes(4) + volume.to_bytes(4)
    sample = prefix + first + second
    footer = b"TAG" + bytes(125)
    size = len(prefix) + volume + len(footer)
    info = {"codec": "mp3", "sample_rate": 44100, "channels": 2}
    assert media_metadata("audio/mpeg", sample, footer, size) == {**info, "duration_ms": 26122}
    assert media_metadata("audio/mpeg", sample, footer, size - 1) == info
    first[44:48] = (2**32 - 1).to_bytes(4)
    assert media_metadata("audio/mpeg", first + second, b"", volume) == info
    assert not media_metadata("audio/mpeg", sample[:-1], footer, size)
    assert not media_metadata("audio/mpeg", first + bytes(600), b"", volume)
    assert not media_metadata("audio/mpeg", b"ID3\x03\x00\x00\x80\x00\x00\x00" + sample, b"", size)


def test_mp3_without_frame_count_does_not_guess_duration():
    """MPEG-2 单声道音频在没有帧索引时保留已确认的采样率和声道。"""
    frame = b"\xff\xf3\x84\xc0" + bytes(188)
    assert media_metadata("audio/mpeg", frame * 2, b"", 192000) == {
        "sample_rate": 24000, "codec": "mp3", "channels": 1,
    }
    for invalid in (b"\xff\xf3\xfc\xc0", b"\xff\xeb\x84\xc0", b"\xff\xf3\x84\x00"):
        assert not media_metadata("audio/mpeg", frame + invalid + bytes(600), b"", 192000)


def test_message_deltas_use_actual_date_fields():
    window = {"command": "references", "start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00Z"}
    message = Plan(scope="message", **window).es_filter()["bool"]["filter"][0]["bool"]
    assert message["minimum_should_match"] == 1
    assert [list(part["range"]) for part in message["should"]] == [["crawled_at"], ["edit_at"]]
    other = Plan(scope="forum", **window).es_filter()["bool"]["filter"][0]["range"]
    assert set(other["update_at"]) == {"gte", "lt"}


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, (0, 9)),
        ("bytes=0-3", (0, 3)),
        ("bytes=7-", (7, 9)),
        ("bytes=-2", (8, 9)),
        ("bytes=0-30", (0, 9)),
        ("bytes=10-", None),
        ("bytes=1-2,5-6", None),
        ("bytes=-0", None),
        ("bytes=-", None),
        ("bytes=5-4", None),
    ],
)
def test_range(value, expected):
    if expected:
        assert range_spec(value, 10) == expected
    else:
        with pytest.raises(ValueError):
            range_spec(value, 10)
