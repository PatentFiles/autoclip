import type { Clip } from './api'
export function cleanMaster(c:Clip) {
 return [...c.exports].sort((a,b)=>b.created_at.localeCompare(a.created_at)).find(e=>!e.base_export_id&&(e.watermark || '')===(c.watermark || '')&&e.ratio===c.ratio&&e.style===c.caption_style)
}
export function currentVersions(c:Clip) {
 const base=cleanMaster(c)
 return base ? [base,...c.exports.filter(e=>e.base_export_id===base.id).sort((a,b)=>b.created_at.localeCompare(a.created_at))] : []
}
export function preferredExport(c:Clip, choice?:string) {
 const versions=currentVersions(c)
 return versions.find(v=>v.id===choice)??versions[0]
}
