import type { LibraryState } from './api'

export function profileName(rows:LibraryState['profiles'], id?:string) {
  const item=rows.find(p=>p.id===id)
  if(!item)return '系统默认'
  const same=rows.filter(p=>p.config.name===item.config.name)
  return item.config.name+(same.length>1?' · 第 '+(same.length-same.indexOf(item))+' 版':'')
}

export function describe(value:string|number|boolean){
  if(typeof value==='boolean')return value?'开启':'关闭'
  return labels[value]??value
}

export const labels:Record<string,string>={
  vector_index:'向量索引',exact:'精确检索',hnsw:'HNSW 近似检索',
  parser:'解析方式',pymupdf:'PyMuPDF',docling:'Docling',mineru:'MinerU 导出',docling_ocr:'Docling OCR',
  strip_headers:'移除重复页眉',normalize_tables:'表格规范化',link_tables:'跨页表格关联',
  detect_tables:'解析表格结构',clean:'年报清洗与跨页表格处理',
  text_strategy:'正文切分',table_strategy:'表格切分',max_chars:'正文字符上限',overlap:'重叠字符',
  include_section_path:'附加章节路径',rows_per_chunk:'每块行数',data_token_budget:'数据 Token 预算',
  mode:'召回方式',aliases:'指标别名扩展',recall_limit:'各路召回数',rrf_k:'RRF 参数 K',
  fusion_limit:'融合候选数',rerank:'BGE 精排',rerank_batch_size:'精排批量大小',
  rerank_max_length:'精排最大长度',expand_neighbors:'相邻块扩展',result_limit:'最多返回块数',
  fixed:'定长',section:'章节',rows:'连续行组',whole:'整表',tokens:'Token 预算',
  bm25:'关键词 · BM25',dense:'向量 · Cosine',hybrid:'混合检索'
}
