import { expect, test } from 'vitest'
import { mergeTurns, type Turn } from '../src/features/conversation/useMessageHistory'

function turn(id:string):Turn {
  return {run_id:id,question:'问题',answer:id,status:'completed',conversation_id:'current'}
}
test('按时间合并重叠历史页，重复提问仍以运行编号区分', () => {
  const turns = mergeTurns([[turn('2'),turn('3')],[turn('1'),turn('2')]], [turn('3'),turn('4')])
  expect(turns.map(row => row.run_id)).toEqual(['1','2','3','4'])
})
test('同一轮优先保留历史，临时交付不覆盖历史内容', () => {
  const turns = mergeTurns([[turn('1')]], [{...turn('1'),answer:'重复'}])
  expect(turns[0].answer).toBe('1')
})
