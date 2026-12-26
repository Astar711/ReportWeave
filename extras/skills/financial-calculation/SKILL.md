---
name: financial-calculation
description: 从有出处的年报数据计算差额、增长率、毛利率、净利率或资产负债率。仅查披露原值时无需计算。
---
# 财务计算

先确认用户需要年报披露值还是自行计算值。要求披露值时直接引用原表。自行计算时先选公式，再找操作数。不要把用户提供的待核对金额当作已查实输入。

1. 查阅 [公式与输入顺序](references/rules.md)。分清营业收入和营业总收入、净利润和归母净利润。保留财年、企业、合并范围、单位、原页及表格行。
2. 复用可信数据。操作数缺失时只补查缺失项目。遇到原报与后期比较列冲突，先调查可比性。跨期脚本限同一报表两列，不能为通过校验虚构相同表号。
3. 调用计算脚本。分母非正、科目不匹配或来源不全时，列出已确认值和受阻原因，不补零。
4. 答复时给出公式、代入值、期间、精度和两条出处。计算口径和公司披露口径不同时分别列示。

## 执行入口

独立使用时在技能目录运行 Python 3.9 及以上版本的 `python scripts/calculate.py < input.json`，输入为 UTF-8 JSON，Windows PowerShell 可用 `Get-Content -Raw -Encoding utf8 input.json | python scripts/calculate.py` 并将管道编码设为 UTF-8。只使用标准库。失败返回 error 并退出 2。输入格式见 [可运行示例](references/examples.md)。
