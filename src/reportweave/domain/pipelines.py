"""一次保存生成一份完整快照，离线参数与在线参数分别生效。"""
from hashlib import sha256
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from reportweave.rag.core.configuration import Retrieval, Slicing


class PipelineSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    schema_version: Literal[1] = 1
    name: str = Field(min_length=1,max_length=80)
    slicing: Slicing = Slicing()
    retrieval: Retrieval = Retrieval()

    def digest(self) -> str:
        data = self.model_dump(mode="json")
        # V1 快照隐含开启这两项，默认值保持旧摘要不变。
        if data["slicing"]["vector_index"] == "hnsw":
            del data["slicing"]["vector_index"]
        if data["slicing"]["parser"] == "pymupdf":
            del data["slicing"]["parser"]
        if not data["slicing"]["docling_ocr"]:
            del data["slicing"]["docling_ocr"]
        for key in ("clean", "detect_tables", "strip_headers", "normalize_tables", "link_tables"):
            if data["slicing"][key]:
                del data["slicing"][key]
        payload = json.dumps(data,sort_keys=True,separators=(",",":"))
        return sha256(payload.encode()).hexdigest()
