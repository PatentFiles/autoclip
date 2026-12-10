import { useEffect, useState, type FormEvent } from 'react'
import { createHashRouter, Navigate, RouterProvider, Link } from 'react-router-dom'
import type { Session } from '@supabase/supabase-js'
import { App } from '../App'
import { CloudNewProject } from '../pages/NewProject'
import {CloudMusicVideoStudio} from './CloudMusicVideoStudio'
import { CloudPricingPage } from './CloudPricingPage'
import { CloudReferralsPage } from './CloudReferrals'
import { CloudIntegrationsPage } from './CloudIntegrations'
import { CloudMonitoringPage } from './CloudMonitoring'
import { CloudPublishingPage } from './CloudPublishing'
import { CloudProjectsPage,CloudProjectDetails } from './CloudProjects'
import { CloudTimelineEditor } from './CloudTimelineEditor'
import { ProfileMediaLibrary } from './CloudMediaLibrary'
import { auth } from './client'
import { ProcessingSettings, connectedDesktop, useCompute } from './Compute'
import { CloudSessionContext, cloudDatabase, useCloudSession, asError } from './CloudData'

type Section='projects'|'library'|'profiles'|'upload'|'rewards'|'drive'|'dropbox'|'monitoring'|'settings'
const titles:Record<Section,string>={
  projects:'My projects',library:'Clip library',profiles:'Profiles & connections',
  upload:'Upload queue',rewards:'Clipping campaigns',drive:'Google Drive',
  dropbox:'Dropbox',monitoring:'Channel monitoring',settings:'Settings'
}
function CloudLayout(){
  const session=useCloudSession()
  const compute=useCompute()
  const [label,setLabel]=useState(session.user.user_metadata?.full_name || session.user.email?.split('@')[0] || 'My workspace')
  useEffect(()=>{
    let active=true
    const db=cloudDatabase()
    async function load(){
      const {data,error}=await db.from('autoclip_profiles')
        .select('id,name').eq('user_id',session.user.id).eq('active',true).maybeSingle()
      if(!active)return
      if(error)return
      if(data?.name){setLabel(data.name);return}
      const {data:existing}=await db.from('autoclip_profiles').select('id,name')
        .eq('user_id',session.user.id).limit(1).maybeSingle()
      if(!active)return
      if(existing){setLabel(existing.name);return}
      const {data:created}=await db.from('autoclip_profiles').insert({
        user_id:session.user.id,name:label,active:true
      }).select('name').single()
      if(active && created?.name)setLabel(created.name)
    }
    void load()
    return ()=>{active=false}
  },[session.user.id])
  useEffect(() => {
    const code = sessionStorage.getItem('autoclip_pending_referral')
    if (!code || !/^[a-f0-9]{16}$/.test(code)) return
    void dbClaimReferral(code)
  }, [session.user.id])
  return <App cloudMode cloudLabel={label} onCloudSignOut={()=>{void (async()=>{if(connectedDesktop)await compute.disconnect();await auth?.auth.signOut()})()}}/>
}
async function dbClaimReferral(code: string) {
  const { data, error } = await cloudDatabase().rpc('autoclip_claim_referral',{p_code:code})
  if (!error && data !== 'sign_in_required') sessionStorage.removeItem('autoclip_pending_referral')
}
function CloudSection({section}:{section:Section}){
  const session=useCloudSession(),db=cloudDatabase()
  const [rows,setRows]=useState<Array<Record<string,unknown>>>([])
  const [loading,setLoading]=useState(true)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const [name,setName]=useState('')
  const [archived,setArchived]=useState(false)
  const [selectedProfile,setSelectedProfile]=useState('')
  const [revision,setRevision]=useState(0)
  const table=section==='projects'||section==='library'?'autoclip_projects':
    section==='profiles'?'autoclip_profiles':
    section==='upload'?'autoclip_upload_queue':
    section==='rewards'?'autoclip_campaigns':
    section==='monitoring'?'autoclip_channels':
    section==='settings'?'autoclip_preferences':'autoclip_connections'
  useEffect(()=>{
    let active=true
    setLoading(true);setError('')
    void db.from(table).select('*').eq('user_id',session.user.id)
      .order(table==='autoclip_preferences'?'updated_at':'created_at',{ascending:false})
      .then(({data,error:err})=>{
        if(!active)return
        if(err)setError(err.message)
        else setRows((data||[]) as Array<Record<string,unknown>>)
        setLoading(false)
      })
    return ()=>{active=false}
  },[table,session.user.id,revision,db])
  const items=rows.filter(r=>section==='projects'?Boolean(r.archived)===archived:section==='library'?r.status==='completed'&&!r.archived:true)
  async function save(e:FormEvent) {
    e.preventDefault();setError('');setNotice('')
    try{
      if(section==='profiles'){
        const {error:err}=await db.from('autoclip_profiles')
          .insert({user_id:session.user.id,name:name.trim(),active:rows.length===0})
        if(err)throw err
      }else if(section==='rewards'){
        const {error:err}=await db.from('autoclip_campaigns')
          .insert({user_id:session.user.id,title:name.trim(),status:'saved'})
        if(err)throw err
      }else if(section==='monitoring'){
        const {error:err}=await db.from('autoclip_channels')
          .insert({user_id:session.user.id,platform:'youtube',handle:name.trim(),enabled:false})
        if(err)throw err
      }
      setName('');setRevision(n=>n+1);setNotice('Saved in Supabase.')
    }catch(err){setError(asError(err))}
  }
  async function archive(id:string,value:boolean){
    const {error:err}=await db.from('autoclip_projects').update({archived:value}).eq('id',id).eq('user_id',session.user.id)
    if(err)setError(err.message);else setRevision(n=>n+1)
  }
  return <div className={'studio-page'+(section==='library'?' ac-wide-library':'')}>
    <header className="ac-page-heading">
      <h1>{titles[section]}{section==='projects'?' ('+items.length+')':''}</h1>
      {(section==='projects'||section==='library')&&<Link to="/new" className="btn btn-primary">+ New project</Link>}
    </header>
    {section==='projects'&&<div className="wc-buttons"><button className="btn btn-ghost" onClick={()=>setArchived(v=>!v)}>{archived?'Active projects':'Deleted projects'}</button></div>}
    {['profiles','rewards','monitoring'].includes(section)&&<section className="ac-panel ac-form">
      <h2>{section==='profiles'?'Add artist profile':section==='rewards'?'Save a clipping campaign':'Track a channel'}</h2>
      <form onSubmit={save} className="wc-buttons"><input required maxLength={200} placeholder={section==='monitoring'?'Channel handle':section==='profiles'?'Artist name':'Campaign name'} value={name} onChange={e=>setName(e.target.value)}/>
        <button className="btn btn-primary" disabled={!name.trim()}>Save</button></form>
    </section>}
    {section==='profiles' && <section className="ac-panel ac-form"><h2>Connected accounts</h2><p>Manage file storage and social publishers from one place.</p><div className="wc-buttons"><Link className="btn btn-primary" to="/integrations">Cloud storage</Link><Link className="btn btn-ghost" to="/socials">Social accounts</Link></div></section>}
    {section==='profiles'&&rows.length>0&&<section className="ac-panel ac-form"><h2>Profile media collection</h2>
      <p>Select an artist profile to manage reusable intros, outros and background music.</p>
      <select value={selectedProfile||String(rows.find(r=>r.active)?.id||rows[0].id)} onChange={e=>setSelectedProfile(e.target.value)}>
        {rows.map(row=><option value={String(row.id)} key={String(row.id)}>{String(row.name)}</option>)}
      </select>
      <ProfileMediaLibrary key={selectedProfile||String(rows.find(r=>r.active)?.id||rows[0].id)} profileId={selectedProfile||String(rows.find(r=>r.active)?.id||rows[0].id)}/>
    </section>}
    {error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
    {loading?<div className="ac-empty-state">Loading workspace…</div>:items.length?
      <section className="ac-panel ac-form">
        {items.map(row=><div className="ac-project-row" key={String(row.id||row.user_id)}>
          <div className="ac-project-row-title"><strong>{String(row.title||row.name||row.handle||row.platform||'Workspace settings')}</strong>
          <small>{String(row.kind||row.status||row.provider||'Saved')} · {row.created_at?new Date(String(row.created_at)).toLocaleDateString():''}</small></div>
          {section==='projects'&&<button className="btn btn-ghost" onClick={()=>void archive(String(row.id),!archived)}>{archived?'Restore':'Archive'}</button>}
        </div>)}
      </section>:<section className="ac-empty-state"><h2>{section==='projects'?'No projects yet':section==='library'?'No exported clips yet':'Nothing saved yet'}</h2>
      <p>{section==='projects'?'Start from New project. Drafts created on the website will be stored in Supabase.':
        section==='library'?'Completed media will appear here once rendering and exports are deployed.':
        section==='upload'?'Your scheduled exports and publishing queue will appear here when platform integrations are connected.':
        section==='drive'||section==='dropbox'?'Account linking requires the hosted OAuth callback service; desktop connections cannot be reused automatically.':
        section==='settings'?'Your workspace preferences will be stored in your account.':
        'This section is ready to store your account data.'}</p></section>}
    {section==='settings'&&<p>Billing and API credentials are managed by secured services; no private keys are stored in browser-editable tables.</p>}
  </div>
}
const router=createHashRouter([{
  path:'/',element:<CloudLayout/>,children:[
    {index:true,element:<Navigate to="/new" replace/>},
    {path:'new',element:<CloudNewProject/>},
    {path:'music/editor/:projectId',element:<CloudMusicVideoStudio editorOnly/>},
    {path:'projects',element:<CloudProjectsPage/>},
    {path:'projects/:projectId',element:<CloudProjectDetails/>},
    {path:'projects/:projectId/edit',element:<CloudTimelineEditor/>},
    {path:'billing',element:<CloudPricingPage/>},
    {path:'processing',element:<ProcessingSettings/>},
    {path:'referrals',element:<CloudReferralsPage/>},
    {path:'integrations',element:<CloudIntegrationsPage/>},
    {path:'socials',element:<CloudIntegrationsPage initialTab="social"/>},
    {path:'drive',element:<CloudIntegrationsPage/>},
    {path:'dropbox',element:<CloudIntegrationsPage/>},
    {path:'monitoring',element:<CloudMonitoringPage/>},
    {path:'upload',element:<CloudPublishingPage/>},
    ...(['library','profiles','rewards','settings'] as Section[])
      .map(section=>({path:section,element:<CloudSection section={section}/> })),
    {path:'*',element:<Navigate to="/new" replace/>}
  ]
}])
export function CloudWorkspace({session}:{session:Session}){
  return <CloudSessionContext.Provider value={session}><RouterProvider router={router}/></CloudSessionContext.Provider>
}
