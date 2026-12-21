"""本地 Cross-Encoder 精排。模块导入及单元测试无需安装 PyTorch。"""

from collections.abc import Sequence
from math import isfinite
from pathlib import Path
from typing import Protocol

from reportweave.domain.chunks import Chunk
from reportweave.rag.online.contracts import FusionCandidate, RankedCandidate


class Reranker(Protocol):
    """按候选原顺序返回相关性分数，越大越相关。"""

    def rerank(self, query: str, candidates: Sequence[Chunk]) -> Sequence[float]: ...


class BgeReranker:
    """只读取指定目录的 safetensors，不联网下载、不执行自定义模型代码。"""

    def __init__(self, directory: Path, *, device: str, batch_size: int, max_length: int):
        """一次加载，多轮检索复用。"""
        if not directory.is_dir() or batch_size < 1 or not 8 <= max_length <= 8192:
            raise ValueError("无效的重排模型目录或批处理参数")
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self.torch = torch
        self.device = torch.device(device)
        self.batch_size = batch_size
        self.max_length = max_length
        self.tokenizer = AutoTokenizer.from_pretrained(directory, local_files_only=True)
        model = AutoModelForSequenceClassification.from_pretrained(
            directory, local_files_only=True, use_safetensors=True)
        dtype = torch.float16 if self.device.type == "cuda" else torch.float32
        self.model = model.to(device=self.device, dtype=dtype).eval()

    def rerank(self, query: str, candidates: Sequence[Chunk]) -> list[float]:
        """逐批对问题与原文打分，截断只影响模型输入，保留引用原文。"""
        scores = []
        with self.torch.inference_mode():
            for start in range(0, len(candidates), self.batch_size):
                texts = [c.text for c in candidates[start:start + self.batch_size]]
                encoded = self.tokenizer([query] * len(texts), texts, padding=True, truncation=True,
                                         max_length=self.max_length, return_tensors="pt").to(self.device)
                logits = self.model(**encoded).logits
                scores.extend(logits.float().flatten().cpu().tolist())
        return scores


def rerank(query: str, chunks: Sequence[Chunk], fused: Sequence[FusionCandidate],
           model: Reranker | None) -> tuple[RankedCandidate, ...]:
    """拒绝异常分数或错位回取。分数相同时沿用 RRF 顺序。"""
    if [c.chunk_id for c in chunks] != [f.chunk_id for f in fused]:
        raise ValueError("候选块顺序不匹配")
    if not chunks or model is None:
        return tuple(RankedCandidate(c, f, None) for c, f in zip(chunks, fused))
    scores = model.rerank(query, chunks)
    if len(scores) != len(chunks) or not all(map(isfinite, scores)):
        raise ValueError("重排分数无效")
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    return tuple(RankedCandidate(chunks[i], fused[i], scores[i]) for i in order)
