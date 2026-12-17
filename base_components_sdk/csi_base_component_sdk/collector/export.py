"""将一组站点的结果流式写入执行服务的专用导出目录。"""

import csv
import json
import os
import re
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from ..context import ComponentFailure


class CollectorExport:
    """每次运行独占一个新目录，只有整个组件确认采集完成才发布文件。"""

    def __init__(self, output, run_id: str):
        """校验相对路径并创建本次运行的暂存目录。

        Args:
            output: 旧采集节点的 output 配置。
            run_id: 后端分配的组件运行标识。
        """
        parts = output.split("/") if isinstance(output, str) else []
        if (
            not 1 <= len(parts) <= 8
            or any(
                not part
                or part in (".", "..")
                or part != part.strip()
                or part.endswith(".")
                or len(part.encode("utf8")) > 180
                or re.search(r'[\\:*?"<>|\x00-\x1f\x7f]', part)
                or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])", part.split(".")[0])
                for part in parts
            )
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id)
        ):
            raise ComponentFailure("采集导出只允许专用目录内的相对路径，请修改旧 output 配置")
        self.format = Path(parts[-1]).suffix.lower()
        if self.format not in {".json", ".jsonl", ".csv", ".xml"}:
            raise ComponentFailure("采集导出仅支持 JSON、JSONL、CSV、XML")
        root = Path(os.environ.get("CSI_COLLECTOR_EXPORT_DIR", ""))
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise ComponentFailure("采集导出目录未挂载或不可用")
        self.target = root / run_id
        self.relative = Path(run_id, *parts).as_posix()
        if self.target.exists() or self.target.is_symlink():
            raise ComponentFailure("已有同名运行的采集导出，禁止覆盖")
        self.fields = {}
        self.count = 0
        self.stage = tempfile.TemporaryDirectory(dir=root, prefix=".pending-")
        self.path = Path(self.stage.name, *parts)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.format == ".csv":
                # 混选时不同站点字段可能不同，先落盘再按字段并集写表头。
                self.file = tempfile.TemporaryFile(mode="w+", encoding="utf8", dir=self.stage.name)
            else:
                self.file = self.path.open("x", encoding="utf8", newline="")
                if self.format == ".json":
                    self.file.write("[")
                elif self.format == ".xml":
                    self.file.write('<?xml version="1.0" encoding="utf-8"?>\n<items>\n')
        except BaseException:
            self.close()
            raise

    def write(self, item: dict):
        """逐条暂存通过协议校验的记录，不修改发送给下游的原始对象。"""
        if self.format == ".xml":
            row = ElementTree.Element("item")
            for key, value in item.items():
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", key):
                    raise ComponentFailure("采集导出包含无效的 XML 字段名")
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", text):
                    raise ComponentFailure("采集导出包含无效的 XML 字符")
                ElementTree.SubElement(row, key).text = text
            self.file.write(ElementTree.tostring(row, encoding="unicode") + "\n")
        else:
            if self.format == ".csv":
                self.fields.update(dict.fromkeys(item))
            if self.format == ".json" and self.count:
                self.file.write(",\n")
            json.dump(item, self.file, ensure_ascii=False, allow_nan=False)
            if self.format != ".json":
                self.file.write("\n")
        self.count += 1

    def publish(self, cancelled) -> str:
        """完成编码后原子发布，返回相对于导出根目录的文件名。

        Args:
            cancelled: 写入大文件时检查取消和超时的回调。
        """
        if self.format == ".csv":
            self.file.seek(0)
            with self.path.open("x", encoding="utf-8-sig", newline="") as output:
                writer = csv.writer(output)
                if self.fields:
                    writer.writerow([self._cell(k) for k in self.fields])
                for line in self.file:
                    cancelled()
                    row = json.loads(line)
                    writer.writerow([self._cell(row.get(k, "")) for k in self.fields])
        elif self.format == ".json":
            self.file.write("]\n")
        elif self.format == ".xml":
            self.file.write("</items>\n")
        self.file.close()
        cancelled()
        os.rename(self.stage.name, self.target)
        return self.relative

    @staticmethod
    def _cell(value):
        """保留嵌套字段，防止表格软件把外部文本解释成公式。"""
        if isinstance(value, (list, dict)):
            return json.dumps(value, ensure_ascii=False)
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    def close(self):
        """正常关闭或异常退出时清理未发布的临时数据。"""
        try:
            if hasattr(self, "file"):
                self.file.close()
        finally:
            self.stage.cleanup()
