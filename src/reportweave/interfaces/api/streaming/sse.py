import json


def frame(name, data):
    """使用单行 JSON 防止正文换行污染 SSE 帧。"""
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
