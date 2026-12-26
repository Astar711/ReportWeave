---
name: financial-comparability
description: 调查年报原报值与后续比较列差异，核对单位、重述与会计政策变化。适用于同一财年多份披露冲突。
---
# 跨期口径调查

先确认用户问原始披露、后续列报还是趋势分析。发现同一财年有两个金额时，分别保存报告版本、表名、科目、列头及页码。

1. 按 [核对规则](references/rules.md) 检查是否同一企业、合并范围、财年、科目。用脚本先排除单位差异。
2. 差异仍在时，查后期年报的会计政策变更、前期差错更正、追溯调整或重分类附注。核对生效日期、受影响科目和增减方向，主动查找反证，记录相反说明。
3. 原报查询保留原报值。比较查询优先使用同表可比列并注明报告版本。用户意图不明确且影响结论时并列两值或请求澄清。
4. 输出两个版本、差额、选用依据及未解决项。只有明确披露才能归因。无法确定可比性时暂停增长率计算。

## 执行入口

独立使用时在技能目录运行 Python 3.9 及以上版本的 `python scripts/reconcile.py < input.json`，输入为 UTF-8 JSON，Windows PowerShell 可用 `Get-Content -Raw -Encoding utf8 input.json | python scripts/reconcile.py` 并将管道编码设为 UTF-8。只使用标准库。失败返回 error 并退出 2。输入格式见 [可运行示例](references/examples.md)。
