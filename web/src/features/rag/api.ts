import { json, post } from '../../shared/api/http'

export type Values = Record<string,string|number|boolean>
export type Schema = Record<string,{type:string;enum?:string[];default:string|number|boolean;minimum?:number;maximum?:number}>
export type Options = {slicing:Values;retrieval:Values;name:string}
export type LibraryState = {
  index_version:string
  can_manage_index:boolean
  bound_count:number
  profiles:{id:string;config:Options;created_at:string}[]
  releases:{id:number;profile_id:string;created_at:string}[]
  documents:{document_version_id:string;report_year:number;stock_code:string}[]
}
type Sample = {parsed:number;cleaned:number;page:number;pages:number;count:number;samples:{kind:string;usage:string;text:string}[]}
type Trace = {elapsed_ms:number;stages:Record<string,{id:string;pages:number[];text:string;usage:string}[]>}

export const schema = () => json<{slicing:Schema;retrieval:Schema}>('/rag/components')
export const state = (id:string) => json<LibraryState>('/rag/'+id)
export const save = (id:string,config:Options) => post<{id:string}>('/rag/'+id+'/profiles',config)
export const publish = (id:string,profile:string,expected_release:number|null) =>
  post('/rag/'+id+'/releases',{profile,expected_release})
export const sample = (id:string, document:string, page:number, slicing:Values) =>
  post<Sample>('/rag/'+id+'/preview',{document,page,slicing})
export const debug = (id:string, document:string, query:string, retrieval:Values) =>
  post<Trace>('/rag/'+id+'/debug',{document,query,retrieval})

export type Trial = {document?:string} & Omit<Sample,'page'> & {
  sha256:string
  stats:{text_chunks:number;table_chunks:number;reference_only_chunks:number}
  build_ms?:number
  rows?:{query:string;mode:string;elapsed_ms:number;hits:{id:string;text:string;pages:number[]}[]}[]
}
export function experiment(id:string,file:File,plan:object,extra?:File,remember=false,archive=false){
  const body=new FormData()
  body.append('pdf',file)
  if(extra)body.append('mineru',extra)
  if(remember)body.append('remember','true')
  if(archive)body.append('archive','true')
  body.append('plan',JSON.stringify(plan))
  return json<Trial>('/rag/'+id+'/experiments',{method:'POST',body})
}

export type Build = {
  version:string;base:string;profile:string;status:string
  progress:number;total:number;error:string|null;created_at:string
}
export const builds=(id:string)=>json<Build[]>('/rag/'+id+'/builds')
export const enqueue=(id:string,profile:string)=>post<{version:string}>('/rag/'+id+'/builds',{profile})
export const cancelBuild=(id:string,key:string)=>post('/rag/'+id+'/builds/'+key+'/cancel')

type BenchCase={id:string;kind:string;split:string}
type Metrics={recall:number;mrr:number;ndcg:number;hit:number;complete:number}
export type Benchmark={
  index_version:string;dataset:string;split:string;k:number
  results:{name:string;config:Values;summary:{
    total:number;failed:number;p50_ms:number|null;p95_ms:number|null;stages:Record<string,Metrics>
  };rows:{id:string;question:string;failed:boolean;ms:number|null;no_evidence:string[]
    stages:Record<string,{recall:number;rr:number;ndcg:number;ranks:Record<string,number|null>}>}[]}[]
}
export const bank=(id:string)=>json<{dataset:string;cases:BenchCase[]}>('/rag/'+id+'/benchmark')
export const evaluate=(id:string,index_version:string,dataset:string,cases:string[],strategies:Record<string,Values>,k:number)=>
  post<Benchmark>('/rag/'+id+'/benchmark',{index_version,dataset,cases,strategies,k})

export type Pointers={current:string;previous:string|null}
export const pointers=(id:string)=>json<Pointers>('/rag/'+id+'/lifecycle')
export const change=(id:string,operation:string,target:string,expected:string)=>
  post<{files?:number;restart?:boolean}>('/rag/'+id+'/lifecycle',{operation,target,expected})
export type Past={id:string;kind:string;created:string;version:string}
export const history=(id:string)=>json<Past[]>('/rag/'+id+'/history')
export const past=(id:string,key:string,remove=false)=>json<{plan:object;result:Trial|Benchmark}>(
  '/rag/'+id+'/history/'+key,remove?{method:'DELETE'}:undefined)
