import { expect,it } from 'vitest'
import { operands,resolveSource } from '../src/features/visualization/resolveSource'
import type { Models } from '../src/shared/api/http'

const answer:Models['AnswerView'] = {
  run_id:'r',conversation_id:'c',status:'completed',answer:'营收持平',
  facts:['a','b'].map((id,i)=>({id,year:2024-i,metric:'营收',unit:'元',value:'100',
    citation:{document_version_id:id,chunk_id:'c',pdf_page:1,quote:'营收'}})),
  computation_records:[{id:'growth',operation:'growth',formula_version:'v1',operand_fact_ids:['a','b'],base_value:'100',result:'0',unit:'%'}],
  point_sources:[[{kind:'fact',id:'b'},{kind:'fact',id:'a'}],[{kind:'calculation',id:'growth'}]],
}
it('同值点按 ID 回链，派生点保留操作数方向',()=>{
  expect(resolveSource(answer,0,0)?.fact?.year).toBe(2023)
  const record=resolveSource(answer,1,0)!.record!
  expect(operands(answer,record).map(f=>f.year)).toEqual([2024,2023])
})
it('旧轮次、无来源点、缺少操作数均不猜测',()=>{
  expect(resolveSource({...answer,point_sources:[]},0,0)).toBeUndefined()
  expect(resolveSource({...answer,facts:[]},1,0)).toBeUndefined()
  expect(resolveSource(answer,0,2)).toBeUndefined()
})
