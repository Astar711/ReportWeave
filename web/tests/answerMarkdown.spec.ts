import { expect, it } from 'vitest'
import { formatAnswer } from '../src/features/chat/answerMarkdown'

it('旧目录按公司分行，隐藏仅解释内部字段的限制',()=>{
  const content=formatAnswer('当前可查看的年报范围如下（依据 list_reports 返回的收录清单）：五粮液（000858）收录 2023、2024、2025 三个年度年报；贵州茅台（600519）收录 2023、2024、2025 三个年度年报。\n限制：可查范围来自 list_reports 工具返回的收录清单，该清单不含年报正文页码或段落出处，因此未生成 facts、citations 引用项。')
  expect(content.html).not.toContain('list_reports')
  expect(content.html.match(/<li>/g)).toHaveLength(2)
  expect(content.notes).toEqual([])
})
it('正文支持分段、强调、列表和表格，保留有效限制',()=>{
  const {html,notes}=formatAnswer('## 收入\n\n**120 元**\n\n- 甲\n- 乙\n\n|年度|值|\n|---|---|\n|2024|120|\n限制：未收录 **2022 年** 年报。')
  for (const tag of ['h2','strong','li','table']) expect(html).toContain('<'+tag+'>')
  expect(notes[0]).toContain('未收录 <strong>2022 年</strong>')
})
it('不执行模型 HTML 或加载远程图片和链接',()=>{
  const {html,notes}=formatAnswer('<script>alert(1)</script> ![跟踪](https://example.org/a) [外链](https://example.org)\n限制：<img src=x onerror=alert(1)> search_report_content')
  expect(html+notes.join('')).not.toMatch(/<(script|img|a\s)|search_report_content/)
})
