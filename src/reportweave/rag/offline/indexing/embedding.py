"""将证据块和查询编码成供向量检索使用的稠密向量。"""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol


class TextEmbedder(Protocol):
    """建库和查询共用的文本编码接口。"""

    @property
    def dimension(self) -> int:
        """返回单个向量的维度。"""
        ...

    def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """按输入顺序生成向量。"""
        ...


class BgeM3Embedder:
    """从本地加载 BGE-M3，输出归一化的 1024 维 CLS 向量。"""

    dimension = 1024

    def __init__(
        self,
        model_directory: Path,
        *,
        device: str = "cuda",
        batch_size: int = 4,
        max_length: int = 2048,
    ) -> None:
        """加载一次模型供多批编码使用，输入上限包含特殊词元。"""
        if batch_size < 1:
            raise ValueError("batch_size 必须大于 0")
        if not 3 <= max_length <= 8192:
            raise ValueError("max_length 必须在 3 到 8192 之间")
        if not model_directory.is_dir():
            raise FileNotFoundError(f"找不到本地 BGE-M3 模型目录：{model_directory}")

        # 仅在构造编码器时加载推理依赖，关键词流程可以在基础环境运行。
        import torch
        from transformers import AutoModel, AutoTokenizer

        self._torch = torch
        self.device = torch.device(device)
        if self.device.type not in {"cpu", "cuda"}:
            raise ValueError("device 必须是 CPU 或 CUDA 设备")
        if self.device.type == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("当前 Python 环境无法使用 CUDA，请使用项目 CUDA 环境或显式选择 CPU")

        self.batch_size = batch_size
        self.max_length = max_length
        self._tokenizer = AutoTokenizer.from_pretrained(model_directory, local_files_only=True)
        self._model = AutoModel.from_pretrained(model_directory, local_files_only=True)
        if self._model.config.hidden_size != self.dimension:
            raise ValueError(f"BGE-M3 模型的隐藏层维度应为 {self.dimension}")
        dtype = torch.float16 if self.device.type == "cuda" else torch.float32
        self._model.to(device=self.device, dtype=dtype).eval()

    def embed(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """分批编码并保持输入顺序，超长输入按 max_length 截断。"""
        if isinstance(texts, str) or any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError("texts 必须是一组非空白文本")

        vectors: list[tuple[float, ...]] = []
        with self._torch.inference_mode():
            for start in range(0, len(texts), self.batch_size):
                batch = list(texts[start : start + self.batch_size])
                encoded = self._tokenizer(
                    batch, padding=True, truncation=True, max_length=self.max_length, return_tensors="pt"
                ).to(self.device)
                # BGE-M3 的稠密表示取首词元，再用 float32 做 L2 归一化。
                dense = self._model(**encoded).last_hidden_state[:, 0].float()
                dense = self._torch.nn.functional.normalize(dense, p=2, dim=1)
                if dense.shape != (len(batch), self.dimension):
                    raise ValueError("模型返回的向量条数或维度与输入不符")
                valid = self._torch.isfinite(dense).all(dim=1) & dense.ne(0).any(dim=1)
                if not valid.all().item():
                    raise ValueError("模型返回了非有限向量或零向量")
                vectors.extend(tuple(vector) for vector in dense.cpu().tolist())
        return tuple(vectors)
