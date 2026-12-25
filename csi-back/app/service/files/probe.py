"""从有限的头尾样本读取媒体技术字段，不解码影音、不生成临时访问地址。"""

from io import BytesIO
import re
import wave

MAX_IMAGE_PIXELS = 32_000_000


def boxes(head: bytes, tail=b"", size=None):
    """按容器声明的偏移遍历 ISO BMFF 盒，只读取样本覆盖的完整盒。

    Args:
        head: 文件头或上级盒的完整内容。
        tail: 可选文件尾，用来覆盖媒体数据之后的 moov。
        size: 整个对象的长度。未提供时仅遍历 head。
    """
    if size is None:
        size = len(head)
    if tail and size <= len(head) + len(tail):
        head = head[: size - len(tail)] + tail
        tail = b""
    start = 0
    for _ in range(512):
        data, offset = head, start
        if tail and start >= size - len(tail):
            data, offset = tail, start - (size - len(tail))
        if offset + 8 > len(data):
            return
        length = int.from_bytes(data[offset : offset + 4])
        kind = data[offset + 4 : offset + 8]
        header = 8
        if length == 1:
            header = 16
            if offset + header > len(data):
                return
            length = int.from_bytes(data[offset + 8 : offset + 16])
        elif length == 0:
            length = size - start
        if length < header or start + length > size:
            return
        if offset + length <= len(data) and kind != b"mdat":
            yield kind, data[offset + header : offset + length]
        start += length


def movie_metadata(head: bytes, tail: bytes, size: int) -> dict:
    """解析可完整定位的影片头和首个视频轨，截断或未知字段不做推算。"""
    info = {}
    movie = next((data for kind, data in boxes(head, tail, size) if kind == b"moov"), b"")
    for kind, data in boxes(movie):
        if kind == b"mvhd" and data[:1] in (b"\x00", b"\x01"):
            offset, width = (20, 8) if data[0] else (12, 4)
            if len(data) < offset + 4 + width:
                continue
            scale = int.from_bytes(data[offset : offset + 4])
            ticks = int.from_bytes(data[offset + 4 : offset + 4 + width])
            if scale and 0 < ticks < (1 << (8 * width)) - 1 and ticks * 1000 // scale < 2**63:
                info["duration_ms"] = ticks * 1000 // scale
        if kind != b"trak" or "width" in info:
            continue
        track = dict(boxes(data))
        media = dict(boxes(track.get(b"mdia", b"")))
        if media.get(b"hdlr", b"")[8:12] != b"vide":
            continue
        header = track.get(b"tkhd", b"")
        if len(header) in (84, 96):
            width, height = int.from_bytes(header[-8:-6]), int.from_bytes(header[-4:-2])
            if width and height:
                info.update(width=width, height=height)
        table = dict(boxes(media.get(b"minf", b""))).get(b"stbl", b"")
        codec = dict(boxes(table)).get(b"stsd", b"")[12:16]
        if re.fullmatch(rb"[A-Za-z0-9_-]{4}", codec):
            info["codec"] = codec.decode("ascii")
    return info


# MPEG-1 和低采样率 Layer III 的码率索引，0 和 15 不用于推算帧长。
LAYER3_KBPS = {
    True: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    False: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}


def layer3_header(data: bytes) -> tuple[int, int, int, int] | None:
    """按 MPEG Layer III 的版本和码率索引校验帧头。

    Args:
        data: 从预期帧边界取得的四个字节。
    Returns:
        版本、采样率、声道和整帧长度。保留位或自由码率返回空值。
    """
    if len(data) != 4 or data[0] != 255 or data[1] >> 5 != 7 or (data[1] >> 1) & 3 != 1:
        return None
    version, bitrate, freq = (data[1] >> 3) & 3, data[2] >> 4, (data[2] >> 2) & 3
    if version == 1 or bitrate in (0, 15) or freq == 3 or data[3] & 3 == 2:
        return None
    rate = (44100, 48000, 32000)[freq] // {3: 1, 2: 2, 0: 4}[version]
    channels = 1 if data[3] >> 6 == 3 else 2
    factor = 144000 if version == 3 else 72000
    length = factor * LAYER3_KBPS[version == 3][bitrate] // rate + ((data[2] >> 1) & 1)
    return version, rate, channels, length


def media_metadata(mime: str, head: bytes, tail: bytes, size: int) -> dict:
    """从有界样本提取技术字段，缺少依据时不推算。

    Args:
        mime: 通过字节探测确认的媒体格式。
        head: 从原件起点读取的样本。
        tail: 原件末尾样本，短文件可以为空。
        size: 经核验的原件完整长度。
    Returns:
        可确定的格式字段，探测不到时返回空字典。
    """
    if mime == "image/webp":
        # WebP 的完整解码器需要文件末尾。截断样本只读取可核实的首块尺寸。
        if (
            not 30 <= len(head) <= size
            or head[:4] != b"RIFF"
            or head[8:12] != b"WEBP"
            or int.from_bytes(head[4:8], "little") + 8 != size
        ):
            return {}
        kind, length = head[12:16], int.from_bytes(head[16:20], "little")
        if kind == b"VP8X":
            if length != 10 or size < 40 or head[20] & 0xC1 or any(head[21:24]):
                return {}
            width = int.from_bytes(head[24:27], "little") + 1
            height = int.from_bytes(head[27:30], "little") + 1
        elif length + (length & 1) + 20 != size:
            return {}
        elif kind == b"VP8L" and length > 5 and head[20] == 0x2F and head[24] < 32:
            frame = int.from_bytes(head[21:25], "little")
            width, height = (frame & 0x3FFF) + 1, ((frame >> 14) & 0x3FFF) + 1
        elif kind == b"VP8 " and length > 10 and not head[20] & 1 and head[23:26] == b"\x9d\x01\x2a":
            width = int.from_bytes(head[26:28], "little") & 0x3FFF
            height = int.from_bytes(head[28:30], "little") & 0x3FFF
        else:
            return {}
        return {"width": width, "height": height} if 0 < width * height <= MAX_IMAGE_PIXELS else {}
    if mime in {"video/mp4", "audio/mp4", "video/quicktime"}:
        return movie_metadata(head, tail, size)
    if mime == "audio/mpeg":
        start = 0
        if head.startswith(b"ID3"):
            if len(head) < 10 or head[3] not in (2, 3, 4) or head[4] == 255 or max(head[6:10]) >= 128:
                return {}
            # 跳过标签，不扫描正文中的同步字或读取标题、封面等内容。
            start = 10 + sum(head[6 + i] << (7 * (3 - i)) for i in range(4))
            if head[3] == 4 and head[5] & 16:
                start += 10
        first = layer3_header(head[start : start + 4])
        if not first:
            return {}
        version, rate, channels, length = first
        end = start + length
        second = layer3_header(head[end : end + 4])
        if not second or second[:3] != first[:3] or end + second[3] > min(size, len(head)):
            return {}
        info = {"codec": "mp3", "sample_rate": rate, "channels": channels}
        side = (17, 32) if version == 3 else (9, 17)
        offset = start + 4 + side[channels - 1]
        tag = head[offset : min(offset + 16, end)]
        # 帧数和字节数必须同时存在，拒绝用第一帧的码率估算变码率音频时长。
        if len(tag) == 16 and tag[:4] in (b"Info", b"Xing") and int.from_bytes(tag[4:8]) & 3 == 3:
            frames, volume = int.from_bytes(tag[8:12]), int.from_bytes(tag[12:16])
            footer = 128 if (tail or head)[-128:-125] == b"TAG" else 0
            samples = 1152 if version == 3 else 576
            rates = LAYER3_KBPS[version == 3]
            low = samples * 125 * rates[1] // rate
            high = samples * 125 * rates[-1] // rate + 1
            if volume == size - start - footer and 0 < frames * low <= volume - length <= frames * high:
                info["duration_ms"] = frames * samples * 1000 // rate
        return info
    if mime in {"audio/wav", "audio/x-wav"}:
        with wave.open(BytesIO(head), "rb") as audio:
            rate, channels = audio.getframerate(), audio.getnchannels()
            frames = audio.getnframes()
            if rate and 0 < frames * channels * audio.getsampwidth() <= size:
                return {"duration_ms": frames * 1000 // rate, "sample_rate": rate, "channels": channels}
    if mime == "application/pdf" and size == len(head):
        from pypdf import PdfReader

        document = PdfReader(BytesIO(head), strict=True)
        if not document.is_encrypted:
            pages = int(document.root_object["/Pages"]["/Count"])
            if 0 < pages <= 1_000_000:
                return {"pages": pages}
    return {}
