"""按清单逐页提取，不推断缺失的原件、指标或财年。"""

import json
import re
from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from reportweave.infrastructure.companies import companies

CONFIG = Path("configs/evaluation")


class Report(BaseModel):
    """同一公司财年只允许一份原件，可给每个章节单独指定页码。"""

    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^\d{6}$")
    year: int = Field(ge=1000, le=9999)
    file: str
    pages: dict[str, int]
    metrics: list[str]
    combined_thousands: bool = False


def inputs(config=CONFIG):
    """读取独立配置目录，企业目录与线上共用，便于在临时目录验证新配置。"""
    catalog = companies(config.parent / "companies.json")
    reports = [
        Report.model_validate_json(line)
        for line in (config / "reports.jsonl").read_bytes().splitlines()
        if line.strip()
    ]
    metrics = json.loads((config / "metrics.json").read_bytes())
    plan = json.loads((config / "templates.json").read_bytes())
    if not reports or len({(r.code, r.year) for r in reports}) != len(reports):
        raise ValueError("报告清单为空或公司年度重复")
    for key, spec in metrics.items():
        if not key or not spec.get("section") or not spec.get("label"):
            raise ValueError(f"指标缺少名称或章节 {key}")
        if "pattern" in spec:
            if re.compile(spec["pattern"]).groups != 1:
                raise ValueError(f"正文规则必须恰有一个捕获组 {key}")
        elif spec.get("unit") not in ("元", "万元", "亿元") or spec.get("basis") not in ("合并", "母公司"):
            raise ValueError(f"金额单位或口径不受支持 {key}")
    for r in reports:
        if (
            r.code not in catalog
            or len(set(r.metrics)) != len(r.metrics)
            or not set(r.metrics) <= metrics.keys()
        ):
            raise ValueError(f"企业或指标配置错误 {r.file}")
    return catalog, sorted(reports, key=lambda r: (r.code, r.year)), metrics, plan


def extract_facts(directory=None, config=CONFIG):
    """匹配正文捕获组或同一行相邻两年金额。比较列只在等值且口径相同时合并。"""
    import pymupdf

    catalog, reports, metrics, plan = inputs(config)
    root = Path(directory or plan["directory"]).resolve()
    facts, hashes = {}, {}
    for r in reports:
        doc = f"{r.code}_{r.year}"
        path = (root / r.file).resolve()
        if not path.is_relative_to(root):
            raise ValueError(r.file)
        data = path.read_bytes()
        hashes[doc] = sha256(data).hexdigest()
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            cover = re.sub(r"\s+", "", pdf[0].get_text())
            if catalog[r.code].name not in cover or str(r.year) not in cover:
                raise ValueError(f"封面公司或年度不符 {doc}")
            for key in r.metrics:
                spec = metrics[key]
                section, label = spec["section"], spec["label"]
                page = r.pages.get(section, 0)
                if not 1 <= page <= len(pdf):
                    raise ValueError(f"{doc} {section} 页码无效")
                text = pdf[page - 1].get_text()
                fact = dict(metric=label, year=r.year, code=r.code)
                if "pattern" in spec:
                    match = re.search(spec["pattern"], re.sub(r"\s+", "", text))
                    if not match or not match[1]:
                        raise ValueError((doc, label))
                    fact["value"] = match[1]
                    quote = match[0][: match.end(1) - match.start()]
                    prior = None
                elif r.combined_thousands:
                    # 四列表只取前两列合并收入，保留原文，统一以元作为评估真值。
                    section = "合并及公司利润表"
                    table = " ".join(text.split()).partition(section)[2]
                    pair = rf"{r.year}\s*年度\s+{r.year - 1}\s*年度"
                    header = re.search(rf"金额单位为人民币千元.*?{pair}\s+{pair}\s+合并 合并 公司 公司", table)
                    if not header or label not in ("营业收入", "营业总收入") or spec["basis"] != "合并" or spec["unit"] != "元":
                        raise ValueError((doc, section, label))
                    row = re.search(re.escape(label) + r" (?:四\(\d+\), 十八\(\d+\) )?([\d,]+) ([\d,]+) [\d,]+ [\d,]+", table[header.end():])
                    if not row:
                        raise ValueError((doc, label))
                    quote = row[0]
                    values = [str(int(v.replace(",", "")) * 1000) + ".00" for v in row.groups()]
                    fact.update(value=values[0], basis="合并", unit="元", section=section, original_unit="千元", original_values=list(row.groups()))
                    prior = facts.get(f"{r.code}_{r.year - 1}_{key}")
                    comparison = values[1]
                else:
                    table = " ".join(text.split()).partition(section)[2]
                    header = rf"单位[:：]\s*(?:人民币)?{re.escape(spec['unit'])}.*?{r.year}\s*年度\s+{r.year - 1}\s*年度"
                    head = re.search(header, table)
                    row = (
                        re.search(
                            re.escape(label) + r"\s+(?:(?:五、)?\d{1,2} )?(-?[\d,]+\.\d\d) (-?[\d,]+\.\d\d)",
                            table[head.end() :],
                        )
                        if head
                        else None
                    )
                    if not row:
                        raise ValueError((doc, section, page, label))
                    quote = row[0]
                    fact.update(value=row[1].replace(",", ""), basis=spec["basis"], unit=spec["unit"])
                    if plan["version"] > 1:
                        fact["section"] = section
                    prior = facts.get(f"{r.code}_{r.year - 1}_{key}")
                    comparison = row[2].replace(",", "")
                source = dict(doc=doc, page=page, quote=quote)
                facts[f"{doc}_{key}"] = dict(**fact, sources=[source])
                if (
                    prior
                    and prior["value"] == comparison
                    and prior["basis"] == fact["basis"]
                    and prior["unit"] == fact["unit"]
                ):
                    prior["sources"].append(source)
    return facts, hashes
