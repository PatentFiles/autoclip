# Connect accounts and schedule clips in AutoClip Desktop

Open **Profiles & connections** on the computer running AutoClip. Select the artist in the top-right corner, or use **Add another profile** and **Create and switch**. Under **Artist identity**, enter the artist’s handles and recurring hashtags, then click **Save artist details**. Those values add credits to posts. Each destination also needs its own authorization.

**Google Drive & YouTube** and **Direct connections** publish or archive through the providers themselves. The desktop scheduler has no monthly service fee. X bills its developer app for API usage. Other providers can require app approval, a commercial agreement, storage space or a paid plan at the usage level you choose. Third-party AI usage is billed by the selected provider. You can choose a local model in **Settings**.

## Google Drive and YouTube

If **Connect Google Drive** or **Connect YouTube** is already enabled, skip to step 4. Each artist grants access to their own Google accounts.

1. Create a project in Google Cloud. In **APIs & Services → Library**, enable **Google Drive API**, **Google Picker API**, and **YouTube Data API v3**. [Google API library](https://console.cloud.google.com/apis/library)
2. Open **Google Auth Platform**. Under **Branding**, configure the app name, support address and developer contact. Under **Audience**, choose **External** for accounts outside your Workspace organization. In Testing, add every intended Google email under **Test users**, including the developer’s email. Under **Data Access**, add `https://www.googleapis.com/auth/drive.file`, `https://www.googleapis.com/auth/youtube.readonly`, and `https://www.googleapis.com/auth/youtube.upload`. AutoClip requests Drive and YouTube access in separate sign-ins. [Configure Google consent](https://developers.google.com/workspace/guides/configure-oauth-consent)
3. Under **Clients**, create a **Desktop app** OAuth client and download its JSON. In AutoClip, expand **Set up Google sign-in** and use **Import Desktop client JSON**. The Desktop client uses a callback on a temporary loopback port. An installer built with the developer’s Google Desktop client can offer sign-in immediately. [Desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app)
4. Click **Connect Google Drive**, sign in, and approve. Open **Google Drive → Choose videos in Google Drive**, select videos and click **Insert** in Google Picker. Back in AutoClip, open the Drive library for that account and click **Refresh** if needed. Click **Use video**, check **Clip settings**, and create the project. The library shows files the account has shared with AutoClip. [Desktop Google Picker](https://developers.google.com/workspace/drive/picker/guides/desktop-mobile-picker)
5. Click **Connect YouTube**. Select the account and intended channel or Brand Account, approve access, and check the displayed channel name. You can now browse uploads through the YouTube Data API and choose this account in **Upload queue**. For a first upload, select **private** and set the video’s actual audience.
6. For public distribution, plan for Google’s OAuth verification and YouTube’s separate API compliance audit. With these scopes an external app in Testing normally receives refresh tokens that expire in seven days. Uploads from an unaudited YouTube API project created after July 28, 2020 are restricted to private viewing regardless of the visibility selected in AutoClip. [Google token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) · [YouTube upload restrictions](https://developers.google.com/youtube/v3/docs/videos/insert)

## Direct connections

### Dropbox

1. Create a scoped app in Dropbox App Console. Choose **Full Dropbox** to let an artist browse existing folders, or **App folder** for a dedicated folder. Enable `account_info.read`, `files.metadata.read`, `files.content.read` and `files.content.write`. Register the exact redirect URI `http://localhost:8000/connect/dropbox`. Check the app’s development-user and production access settings when sharing it. [Dropbox App Console](https://www.dropbox.com/developers/apps) · [Dropbox permissions](https://www.dropbox.com/developers/reference/developer-guide)
2. In **Direct connections → Dropbox**, paste the **Public Dropbox app key** and click **Save app key**. A configured installer can supply this key. Click **Connect Dropbox → Sign in to Dropbox**, authorize the requested permissions, then return to AutoClip.
3. Click **Open Dropbox videos** or select **Dropbox** on **New project**. Open a folder and pick its video to create a project. To archive an export, select the Dropbox account in **Upload queue** or under the monitor’s **Store finished clips**.

### Facebook Pages and Instagram Reels

1. In Meta for Developers, configure the publishing app for the Facebook Page. Sign in as a person with permission to create content for that Page. Request `pages_show_list`, `pages_read_engagement` and `pages_manage_posts` for Facebook. For Instagram, connect a Business or Creator Instagram account to that Page and request `instagram_basic` and `instagram_content_publish`. For people beyond the app’s test roles, complete the applicable Meta App Review and access-level requirements. [Meta Pages setup](https://developers.facebook.com/docs/pages-api/getting-started/) · [Instagram publishing](https://developers.facebook.com/docs/instagram-platform/content-publishing/)
2. Use **Graph API Explorer** with your own app or its approved Facebook Login flow to obtain the authorized user token. Request `/me/accounts?fields=id,name,access_token` and copy the **access_token** for the intended Page. For ongoing use follow Meta’s long-lived token procedure. Keep tokens private. [Page access tokens](https://developers.facebook.com/docs/pages-api/getting-started/) · [Graph API Explorer](https://developers.facebook.com/tools/explorer/)
3. In **Facebook Pages and Instagram Reels**, choose **Facebook Page**, paste its **Page access token**, and click **Verify and connect**. Repeat with **Instagram professional account** if you also want Instagram. Check the returned account name for each destination. Reconnect here if permissions are revoked or the Page token expires.

### Bluesky

1. Sign into the artist’s Bluesky-hosted account, verify its email, and create a dedicated app password. [Bluesky app passwords](https://bsky.app/settings/app-passwords)
2. In **Bluesky**, enter the full **Bluesky handle** and **App password**, then click **Connect Bluesky**. The account can be selected in the upload queue. Bluesky applies its video allowance and media restrictions. [Bluesky video uploads](https://docs.bsky.app/docs/tutorials/video)

### Threads

1. In the Meta developer app, enable the Threads API, authorize the artist with `threads_basic` and `threads_content_publish`, and exchange the short-lived user token for a long-lived Threads token. External users require the appropriate approved access. [Threads setup](https://developers.facebook.com/docs/threads/get-started/) · [Long-lived Threads tokens](https://developers.facebook.com/docs/threads/get-started/long-lived-tokens/)
2. Connect Dropbox to this artist profile. Under **Threads**, select **Dropbox account for temporary videos**, paste **Threads user token**, then click **Connect Threads**. AutoClip stages each clip in Dropbox, sends Meta a temporary download link and requests removal of the staging copy after processing. AutoClip refreshes eligible long-lived tokens during use. An expired grant requires another sign-in through the developer app.

### X

1. In X Developer Console, create a **Native App**, enable OAuth 2.0 with read and write access and configure billing or credits. Register the exact callback shown in AutoClip, normally `http://127.0.0.1:8000/connect/x`. The requested scopes are `tweet.read`, `tweet.write`, `users.read`, `media.write`, and `offline.access`. [X Developer Console](https://console.x.com/) · [X API pricing](https://docs.x.com/x-api/getting-started/pricing)
2. Under **X**, save the **Public client ID** with **Save client ID**. If supplied by the installer, go straight to **Connect X account**. Authorize the artist account and check the handle. Select one X account for each clip. [X automation rules](https://help.x.com/en/rules-and-policies/x-automation)

### Reddit

1. Request explicit Reddit Data API approval for the actual use case. Commercial use requires Reddit’s permission and a contract. After approval, register an **installed app**, set `http://localhost:8000/connect/reddit` as its redirect URI and obtain the public client ID. [Reddit developer access](https://support.reddithelp.com/hc/en-us/articles/14945211791892-Developer-Platform-Accessing-Reddit-Data) · [Responsible Builder Policy](https://support.reddithelp.com/hc/en-us/articles/16471395473812)
2. In **Reddit → Configure Reddit app**, enter **Public client ID** and the developer’s Reddit username, then click **Save app**. Click **Connect Reddit** and approve `identity`, `read`, `submit` and `flair` with permanent access. Use **Return to Profiles and connections** and verify the displayed Reddit username.
3. Select a thumbnail in the clip editor. In **Upload queue** select the Reddit destination, enter a subreddit, click **Load post flairs**, and pick a required flair. At delivery AutoClip checks the community’s current video and flair settings. Match each post to its community and follow Reddit’s rules for automated activity. [Native video submission](https://praw.readthedocs.io/en/stable/code_overview/models/subreddit.html)

### TikTok inbox

1. Register an app with TikTok for Developers. Enable **Login Kit for Desktop** and **Content Posting API**, obtain approval for `user.info.basic` and `video.upload`, and register `http://127.0.0.1:8000/connect/tiktok` as the redirect URI. [TikTok developer apps](https://developers.tiktok.com/apps/) · [TikTok inbox upload](https://developers.tiktok.com/doc/content-posting-api-get-started-upload-content/)
2. Under **TikTok inbox → TikTok developer app**, enter the approved **Client key** and **Client secret**, then click **Save on this computer**. The owner supplies these credentials privately on that machine. Click **Connect TikTok → Continue to TikTok** and authorize the artist’s account.
3. Choose the inbox delivery mode. At release time AutoClip transfers the video to the creator’s TikTok inbox. Open the phone notification, copy the prepared caption from **Delivery history**, review the post, and publish in TikTok. Check the receipt in AutoClip for the upload’s status.

## Create a project from a saved YouTube page

1. Open **New project → Import from YouTube → Saved YouTube page → Add a YouTube page…**. Enter a name, @handle or channel URL. Click **Find channel**, check its identity, and click **Save channel**.
2. Select the saved page to open its upload thumbnails. Use **Load more videos** to browse older uploads, including public Shorts. Choose source material you own or that the creator or campaign permits you to repurpose.
3. Select a single video and click **Create clip project**, or select several in playback order, move them up or down, enter a mashup title, and click **Join videos and create project**. You can change pages in the open picker to add videos from another saved channel. AutoClip downloads the selected sources, combines them locally, and sends the resulting timeline through transcription and highlight selection.

## Post an edited clip or schedule a batch

1. Open **Upload queue → Edited clips**, choose the finished project, add clips in release order and choose the correct video version. Under **Campaign & collaborators**, choose credits, recurring hashtags and any clipping reward campaign.
2. In **Destination settings**, choose accounts and their platform options. Use **Select for all clips** to apply an account across a batch. Review each clip’s individual assignments and editable metadata. **Generate copy locally** is available for a configured local model.
3. For immediate delivery select **Post now…**, review the exact exports/accounts, and click **Confirm post now**. For scheduled deliveries, choose **First release**, IANA time zone and **Minutes between clips**, then **Preview schedule → Confirm schedule**.
4. Check **Delivery history**. Use **Check receipt** where available. A processing receipt can arrive before a public permalink. If a delivery is interrupted, check the destination account before initiating another upload.

## Monitor multiple channels and maintain a clip reserve

1. Open **Channel monitoring**, check the saved channels for the active artist, and choose whether to **Use older uploads to fill the vault**. With this option off, the first scan records a starting point for future uploads.
2. Set the polling interval, **Source videos per day**, **Maximum clips per video**, and **Unpublished clips to keep**. Choose **When a video is available**, **Once an hour**, or **At selected times**. Times use the IANA zone shown, such as `America/Phoenix`. Choose this computer or add a Drive/Dropbox copy under **Store finished clips**.
3. For a manual review workflow, enable monitoring and leave automatic releases unchecked. Finished projects and exports are available in **My projects**, **Clip library** and **Upload queue**. For automatic scheduling, enable **Automatically schedule finished clips to selected accounts**, choose destinations, their options and posting times. **Use saved upload options** imports the profile’s saved destination options, hashtags and campaign selection. Click **Enable monitoring** and **Save monitor**.
4. Example settings for a 50-clip reserve and five releases a day are a target of **50** and posting times **07:00, 10:00, 13:00, 16:00, 19:00**. The source-video limit counts inputs. The number of usable exports depends on the footage. AutoClip prepares projects until the reserve is filled and plans release slots within the next 24 hours as clips become available.
5. Keep AutoClip running, the machine awake and the network connected. The monitor polls on this computer and resumes from saved history after restart. **Check now** asks for an early scan. Check **Vault and activity** for blocked imports or plans. After correcting a missing destination setting or thumbnail, choose **Replan blocked clips**. If several posting slots passed while AutoClip was offline, only the newest eligible slot can run within five minutes. Older monitor releases are held. Use **Replan missed releases** to move unsent destinations to future slots. Pausing the monitor stops new planning. Cancel existing queued deliveries individually in **Upload queue**.

## Track a clipping campaign

1. Join the creator’s campaign on Content Rewards or Clipster. Connect the destination account there and read the permitted sources, platform, disclosures, payout terms, submission deadline and approval requirements. Rates and eligible views are campaign-specific. [Content Rewards](https://contentrewards.com/) · [Clipster](https://app.clipster.gg/)
2. In **Clipping campaigns → Add a campaign**, save its URL, permitted platforms and draft-approval rule. Under **Upload queue → Clipping reward campaign**, choose that brief. If it requires approval, obtain it on the marketplace for the specific export and destination, then mark the matching approval in the queue. Per-export approvals require human review for each new clip.
3. After publication, open **Submission receipts**. Copy the public post URL, open the campaign, and actually submit it there. Return and choose **I submitted this post** to record the action locally. The marketplace reviews the submission, counts eligible views and handles payout.

## Optional Postiz workspace

If you already use Postiz, or want a separately hosted team scheduler, open **Optional Postiz workspace → Publishing service setup**. Direct publishing works independently.

1. For self-hosting, choose **Download self-hosted setup**, extract the starter and follow its README and Mac/Windows launch commands. Install Docker/Compose, configure the server and any required public HTTPS media/callback addresses, and register the provider apps you intend to use. You pay your infrastructure and provider costs. For a managed workspace, choose a Postiz Cloud plan with the channels and API access you need. [Postiz deployment](https://docs.postiz.com/self-host/installation/docker-compose) · [Cloud pricing](https://postiz.com/pricing)
2. In the Postiz calendar, select **Add Channel**, authorize each artist’s account, then copy the workspace API key from developer settings. In AutoClip, enter the self-hosted API address from the starter or click **Use Postiz Cloud address**, paste **Workspace API key**, and click **Connect publishing service**. [Postiz developer settings](https://docs.postiz.com/general/settings/developers)
3. Select **Load channels from Postiz**, check the destinations for the active artist and choose **Save channels to profile**. Repeat for additional artists. When the same channel is connected through more than one route, select one connection for that particular release.
