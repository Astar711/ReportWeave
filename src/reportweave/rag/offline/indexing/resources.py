"""一次性 CLI 和持久化构建使用一致的编码、分词和索引元数据。"""
from hashlib import file_digest
from importlib.metadata import version
from reportweave.rag.offline.indexing.embedding import BgeM3Embedder
from reportweave.rag.offline.indexing.lexical import JiebaTokenizer
from reportweave.domain.indexes import IndexStrategy


def index_resources(settings, document_store):
    lexical_strategy = IndexStrategy(key="jieba", parameters={
        "version": version("jieba"), "mode": "search",
    })
    if settings.user_dictionary is not None:
        with settings.user_dictionary.open("rb") as dictionary:
            lexical_strategy.parameters["user_dictionary_sha256"] = file_digest(dictionary, "sha256").hexdigest()
        lexical_strategy.parameters["user_dictionary"] = str(settings.user_dictionary.resolve())
    tokenizer = JiebaTokenizer(settings.user_dictionary)
    embedder = BgeM3Embedder(
        settings.model_directory, device=settings.device,
        batch_size=settings.embedding_batch_size, max_length=settings.max_length,
    )
    return dict(
        document_store=document_store, tokenizer=tokenizer, embedder=embedder,
        output_directory=settings.output_directory,
        lexical_strategy=lexical_strategy,
        embedding_strategy=IndexStrategy(key="bge-m3", parameters={
            "model_directory": str(settings.model_directory.resolve()),
            "transformers_version": version("transformers"),
            "dimension": embedder.dimension,
            "max_length": embedder.max_length,
            "pooling": "cls",
            "normalization": "l2",
            "device": str(embedder.device),
            "dtype": "float16" if embedder.device.type == "cuda" else "float32",
            "batch_size": embedder.batch_size,
        }),
        write_batch_size=settings.write_batch_size,
    )
