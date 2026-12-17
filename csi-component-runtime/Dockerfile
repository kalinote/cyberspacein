FROM python:3.13-slim

ENV TZ=Asia/Shanghai \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/csi/.venv/bin:${PATH}"

RUN groupadd --gid 10001 csi-components \
    && useradd --uid 10001 --gid 10001 --no-create-home csi-publisher \
    && useradd --uid 10002 --gid 10001 --no-create-home csi-executor \
    && python -m venv /opt/csi/.venv

WORKDIR /opt/csi
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

ARG CSI_RUNTIME_TAG
COPY sdk.sha256 csi_base_component_sdk-${CSI_RUNTIME_TAG}-py3-none-any.whl ./
RUN wheel="csi_base_component_sdk-${CSI_RUNTIME_TAG}-py3-none-any.whl" \
    && echo "$(tr -d '[:space:]' < sdk.sha256)  $wheel" | sha256sum -c - \
    && python -m pip install --no-index --no-deps "./$wheel" \
    && test "$(python -c 'from csi_base_component_sdk import __version__; print(__version__)')" = "${CSI_RUNTIME_TAG%%-*}" \
    && test "$(python -c 'import email, importlib.metadata as md; \
d = md.distribution("csi-base-component-sdk"); \
build = email.message_from_string(d.read_text("WHEEL")).get("Build"); \
print(d.version + ("-" + build if build else ""))')" = "$CSI_RUNTIME_TAG" \
    && python -m pip check

COPY component_runtime/__init__.py component_runtime/artifacts.py component_runtime/component_entry.py component_runtime/review.py component_runtime/runtime.py ./component_runtime/
USER 10002:10001
ENTRYPOINT ["/opt/csi/.venv/bin/python", "-B", "-X", "utf8"]
