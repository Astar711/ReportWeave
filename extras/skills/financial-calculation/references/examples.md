# 独立调用示例

将下方内容保存为 input.json。company 为公司标识，year 为数值所属财年，basis 限合并或母公司，currency 限 CNY，unit 可为元、千元、万元、亿元，value 用无千分位的十进制字符串。source 填原页定位，statement 标识报告版本与表格。

```json
{
  "operation": "gross_margin",
  "left": {
    "company": "示例企业",
    "year": 2024,
    "metric": "营业收入",
    "basis": "合并",
    "currency": "CNY",
    "unit": "元",
    "value": "100",
    "source": "年报第20页",
    "statement": "年报第20页"
  },
  "right": {
    "company": "示例企业",
    "year": 2024,
    "metric": "营业成本",
    "basis": "合并",
    "currency": "CNY",
    "unit": "元",
    "value": "65",
    "source": "年报第20页",
    "statement": "年报第20页"
  }
}
```

预期为毛利率 35.00%。将营业成本替换成营业总成本应被拒绝。
