import { ref, watch } from 'vue'
import { ApiError, message, type Models } from '../../shared/api/http'
import { reportDetail, reportImage } from './reportApi'
import type { Selection } from '../../stores/workbench'

// 每次选择有自己的信号和对象 URL。迟到结果即使忽略了取消信号也不可覆盖新页。
export function useReportPage(selection:()=>Selection|undefined, denied:(error:ApiError)=>void) {
  const url = ref(''), error = ref('')
  const report = ref<Models['ScopedReport']>()
  watch(selection, async (selected,_,cleanup) => {
    url.value = error.value = ''
    report.value = undefined
    if (!selected) return
    const {document_version_id:version,pdf_page:page} = selected.citation
    const controller = new AbortController()
    const signal = controller.signal
    let ownedUrl = ''
    cleanup(() => {
      controller.abort()
      if (ownedUrl) URL.revokeObjectURL(ownedUrl)
    })
    try {
      const detail = await reportDetail(version,signal)
      if (signal.aborted) return
      if (detail.document_version_id !== version) throw Error()
      report.value = detail
      const image = await reportImage(version,page,signal)
      if (!signal.aborted) url.value = ownedUrl = URL.createObjectURL(image)
    } catch (e) {
      if (signal.aborted) return
      if (e instanceof ApiError && [401,403,404].includes(e.status)) denied(e)
      else error.value = message(e)
    }
  }, {immediate:true})
  return {url,report,error}
}
