"""服务端注册可信组件。上传端仅能选择注册名，不能指定导入路径。"""
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Callable
from reportweave.domain.parsed_documents import TextBlock, TableBlock
from reportweave.rag.offline.parsing.adapters import DoclingParser, MinerUParser
from reportweave.rag.offline.parsing.parser import PyMuPdfParser


@dataclass(frozen=True)
class Component:
    key: str
    version: str
    run: Callable
    available: Callable = lambda: True


class Registry:
    def __init__(self):
        self.entries = {}

    def register(self, stage, component):
        group = self.entries.setdefault(stage, {})
        if not component.version or component.key in group:
            raise ValueError("组件已存在或未指定版本")
        group[component.key] = component

    def execute(self, stage, key, *args, **kwargs):
        component = self.entries.get(stage, {}).get(key)
        if not component or not component.available():
            raise ValueError("组件不可用")
        return component.run(*args, **kwargs)

    def catalog(self):
        return {stage: {k:dict(version=c.version, available=c.available()) for k,c in items.items()}
                for stage, items in self.entries.items()}


registry = Registry()


def docling_runtime():
    import os
    default = Path(__file__).resolve().parents[4] / "artifacts/docling-runtime"
    return Path(os.environ.get("RW_DOCLING_PYTHON", default / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python")))


def docling(path, options, export):
    import os
    import subprocess
    from tempfile import TemporaryDirectory
    from pydantic import TypeAdapter
    from reportweave.domain.parsed_documents import ParsedBlock
    runtime = docling_runtime()
    if not runtime.is_file():
        return DoclingParser(ocr=options.docling_ocr).parse(path)
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        "PATH","SYSTEMROOT","TEMP","TMP","HOME","USERPROFILE","LOCALAPPDATA","APPDATA","WINDIR"}}
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[3]), HF_HUB_OFFLINE="1",
               PYTHONUTF8="1", OMP_NUM_THREADS="2")
    with TemporaryDirectory() as folder:
        result = Path(folder) / "parsed.json"
        proc = subprocess.run([str(runtime), "-m", "reportweave.rag.offline.parsing.docling_worker",
            str(path.resolve()), str(result), str(int(options.docling_ocr))],
            env=env, cwd=folder, timeout=900, stdout=subprocess.DEVNULL)
        if proc.returncode:
            raise RuntimeError("Docling 解析失败")
        return TypeAdapter(tuple[ParsedBlock, ...]).validate_json(result.read_bytes())


def mineru(path, options, export):
    if export is None or not Path(export).is_file():
        raise ValueError("缺少该原件对应的 MinerU Content List")
    try:
        return MinerUParser(export).parse(path)
    except (AttributeError, TypeError, KeyError, IndexError) as exc:
        raise ValueError("MinerU Content List 格式异常") from exc


registry.register("parser", Component("pymupdf", "1",
    lambda path, options, export: PyMuPdfParser().parse(path, detect_tables=options.detect_tables)))
registry.register("parser", Component("docling", "1",
    docling, lambda: docling_runtime().is_file() or find_spec("docling") is not None))
registry.register("parser", Component("mineru", "1", mineru))


def parse(path, options, export=None, page=None):
    blocks = registry.execute("parser", options.parser, path, options, export)
    if len(blocks) > 50000:
        raise ValueError("解析块超限")
    result = []
    for block in blocks:
        if not isinstance(block, (TextBlock, TableBlock)):
            raise ValueError("解析组件返回非法块")
        sources = block.sources if isinstance(block, TableBlock) else (block.source,)
        if page is None or any(s.pdf_page == page for s in sources):
            result.append(block)
    return tuple(result)


def sidecar(document):
    return document.archive_path.parent / "mineru" / (document.sha256 + ".json")
