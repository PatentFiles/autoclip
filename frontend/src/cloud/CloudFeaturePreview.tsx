import { Link } from 'react-router-dom'
import { Modal } from '../components/Modal'
import { TimelineFeatureDemo } from './CloudTimelineEditor'

function featureCategory(label:string) {
  const v=label.toLowerCase()
  if(v.includes('timeline')||v.includes('caption'))return 'timeline'
  if(v.includes('channel')||v.includes('monitor'))return 'channels'
  if(v.includes('storage')||v.includes('integrat')||v.includes('connect'))return 'storage'
  if(v.includes('credit')||v.includes('processing')||v.includes('clip'))return 'credits'
  if(v.includes('publish')||v.includes('upload'))return 'publishing'
  if(v.includes('personal ai')||v.includes('key'))return 'providers'
  return 'projects'
}
const destinations:Record<string,string>={
  timeline:'/projects',channels:'/monitoring',storage:'/integrations',
  credits:'/billing',publishing:'/upload',providers:'/settings',projects:'/projects',
}
function DemoRow({title,detail}: {title:string;detail:string}) {
  return <div className="ac-feature-mock-row"><strong>{title}</strong><span>{detail}</span></div>
}
export function CloudFeaturePreview({feature,plan,onClose}:{
  feature:string;plan:string;onClose:()=>void
}) {
  const category=featureCategory(feature)
  return <Modal title={feature} subtitle={'Included in '+plan+' · visual feature preview'} className="ac-feature-preview-modal" onClose={onClose}>
    {category==='timeline'?<>
      <p>Use the Pro <strong>Multitrack Timeline Editor</strong> to view camera cuts, separate audio tracks and captions. Trim clips, change their order, scrub, play, rewind and edit caption text. Save a revision, then queue a new render when its worker is connected.</p>
      <TimelineFeatureDemo/>
      <p>The editor is included with Pro ($25/month), Business and Enterprise. Regular and Free accounts cannot read or write saved Pro timelines.</p>
    </>:<div className="ac-feature-mock">
      <div className="ac-feature-mock-toolbar"><strong>AutoClip</strong><span>{feature}</span><small>INTERFACE PREVIEW</small></div>
      {category==='channels'?<>
        <DemoRow title="@CreatorChannel" detail="Tracked · new upload detected"/><DemoRow title="@InterviewSeries" detail="Tracked · check every 15 minutes"/>
        <DemoRow title="@VideoPodcast" detail="Paused · resume anytime"/>
      </>:category==='storage'?<>
        <DemoRow title="Google Drive" detail="Connect / browse source files"/><DemoRow title="Dropbox" detail="Connect / browse source files"/>
        <DemoRow title="Social channels" detail="YouTube integration · other providers require approved access"/>
      </>:category==='credits'?<>
        <DemoRow title="Available balance" detail="500 processing credits"/>
        <DemoRow title="Standard video clipping" detail="60 source minutes × 1 credit = 60 credits"/>
        <DemoRow title="AI thumbnail" detail="1 image × 10 credits = 10 credits"/>
      </>:category==='publishing'?<>
        <DemoRow title="Finished episode" detail="Choose a completed export"/>
        <DemoRow title="YouTube destination" detail="Connect your publishing channel"/>
        <DemoRow title="Schedule" detail="Choose a time · private by default"/>
      </>:category==='providers'?<>
        <DemoRow title="OpenAI" detail="Your own API key · secure server storage"/>
        <DemoRow title="Processing" detail="Online cloud or your connected computer"/>
        <DemoRow title="Model choices" detail="Availability depends on configured worker and verified rates"/>
      </>:<>
        <DemoRow title="Podcast sessions" detail="Create from video or audio tracks"/>
        <DemoRow title="Clips" detail="Review short-form highlights"/>
        <DemoRow title="Music video arrangement" detail="Organize and reopen projects"/>
      </>}
    </div>}
    <p className="ac-muted">This is an illustrative interface preview, not a screenshot of your private account. Actual controls depend on the installed integrations and deployed media workers.</p>
    <div className="wc-buttons"><Link className="btn btn-ghost" to={destinations[category]} onClick={onClose}>Open this part of AutoClip</Link>
      <button className="btn btn-primary" onClick={onClose}>Close preview</button></div>
  </Modal>
}
