# 独立调用示例

将下方内容保存为 input.json。company 为公司标识，year 为数值所属财年，basis 限合并或母公司，currency 限 CNY，unit 可为元、千元、万元、亿元，value 用无千分位的十进制字符串。source 填原页定位，statement 标识报告版本与表格。

```json
{
  "left": {
    "company": "示例企业",
    "year": 2023,
    "metric": "营业成本",
    "basis": "合并",
    "currency": "CNY",
    "unit": "元",
    "value": "100",
    "source": "2023原报第20页",
    "statement": "2023原报第20页"
  },
  "right": {
    "company": "示例企业",
    "year": 2023,
    "metric": "营业成本",
    "basis": "合并",
    "currency": "CNY",
    "unit": "元",
    "value": "108",
    "source": "2024比较列第21页",
    "statement": "2024比较列第21页"
  }
}
```

预期为差额为 8 元，原因未确定。若第二行财年填 2024，结果为 incompatible。
