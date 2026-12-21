import type { Models } from '../../shared/api/http'

type Answer = Models['AnswerView']

// 只解析当前轮次的两个操作数，旧回答不按数字或展示顺序推测引用。
export function operands(answer: Answer, record: Models['Calculation']) {
  const rows = record.operand_fact_ids.map(id => answer.facts?.find(f => f.id === id))
  return rows.filter((row): row is Models['Fact'] => !!row?.citation)
}

export function resolveSource(answer: Answer, series: number, point: number) {
  const source = answer.point_sources?.[series]?.[point]
  if (!source) return
  if (source.kind === 'fact') {
    const fact = answer.facts?.find(f => f.id === source.id)
    if (fact?.citation) return { fact }
  } else if (source.kind === 'calculation') {
    const record = answer.computation_records?.find(r => r.id === source.id)
    if (record && operands(answer, record).length === 2) return { record }
  }
}
