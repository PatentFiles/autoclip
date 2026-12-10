# AutoClip website and desktop launch

The launch workflows are **clipping, podcast editing, and arranging uploaded footage to a song**. These workflows run on CPUs. A compatible local GPU can accelerate supported operations; generated video is separately disabled.

The website uses a Supabase customer account. The Windows and macOS applications retain the local studio and provide a companion for processing account jobs on the customer's computer. Choose local processing or the online CPU worker before starting a job. Local processing uses no company processing credits; online processing retains the server's subscription, credit, storage, concurrency, and measured-cost checks.

Use [the compute launch runbook](compute-launch.md) for configuration, credentials, verification, and remaining launch gates. A source change or successful frontend build does not establish that a production media job has completed.

The existing published site is on Bolt. A separate Railway frontend service and `https://autoclip-web-production-33387855.up.railway.app` domain have been provisioned for the next deployment; no successful deployment is recorded in this document. Build it with `docker/Dockerfile.web`, public Vite build arguments, port 8080 and `/health`. Keep `https://autoclip.bolt.host` in the API's exact allowed origins during transition.

## Publish the website

1. Keep [PatentFiles/autoclip](https://github.com/PatentFiles/autoclip) and connect Bolt to the intended release commit on `main`. The GitHub identity in Bolt must have access to this repository.
2. Use the repository root. Run `npm ci`, then `npm run typecheck`. `npm run build:bolt` creates root `dist/index.html`. `npm run build` creates both desktop assets and the Bolt build. Do not publish a build using browser-test fixture credentials.
3. Set the public values below in Bolt's **workspace-root `.env`** or build environment. Vite's `envDir: '..'` loads this location, not `frontend/.env.cloud.local`:

   ```dotenv
   VITE_SUPABASE_URL=https://ensljgpzjicdasoljrsj.supabase.co
   VITE_SUPABASE_PUBLISHABLE_KEY=REPLACE_WITH_PROJECT_PUBLISHABLE_KEY
   VITE_CLOUD_API_URL=REPLACE_WITH_DEPLOYED_API_HTTPS_ORIGIN
   VITE_WEBSITE_URL=https://autoclip-web-production-33387855.up.railway.app
   ```

   Rebuild after changing these values. Never place a Supabase server key, database URL, or encryption key in a `VITE_` variable.
4. Keep Supabase email/password authentication enabled. When switching the primary frontend, update the Auth site URL and explicitly allow the new Railway return URLs while retaining the Bolt URLs still in use. Allow only exact production, preview and recovery URLs. Verify confirmation and password-recovery email delivery. Optional Google sign-in is independent of Drive/YouTube connections.
5. Deploy the API and CPU worker in [compute-launch.md](compute-launch.md). Verify API readiness and authenticated queue access from the worker before enabling paid processing; a real render must also renew its lease and settle correctly. Set the resulting API HTTPS origin in `VITE_CLOUD_API_URL`, rebuild, and publish.
6. Use an authorized test customer to sign in, upload private media, create one job of each launch type, inspect the finished media, and confirm the ledger. Browser tests with intercepted HTTP requests are UI checks, not evidence that the deployed worker functions.

## Cloud editing and credits

The CPU worker talks to the API over HTTPS using a dedicated queue token. Configure it from `cloud/.env.cpu.example` with only that token, the API origin and the public Supabase URL. The API retains database access, Supabase storage signing and billing settlement. Its `SUPABASE_SERVER_KEY`, `DATABASE_URL` and `CREDENTIAL_KEK` must remain in API secrets; the worker rejects those credentials. Supabase being connected for project administration does not automatically populate these runtime secrets. The current API still requires an authorized server key to issue private media tickets.

Online CPU processing retains quotes, credit reservations, paid entitlement, object ownership, verified outputs, and failure recovery. Configure Stripe test-mode prices and signed webhooks before testing paid entitlements. Switch to live billing only after a verified test-mode purchase and rendered-output/ledger checks.

Plans and rates live in `catalog/pricing.json`. The server must have measured direct costs before enabling company-funded capabilities. Measure CPU machine time, storage, transfer and failed attempts; a lower hardware hourly price alone does not establish a lower cost per completed edit.

Leave `AUTOCLIP_ENABLE_GENERATION=0`. RunPod generation and Higgsfield are future provider integrations and are not prerequisites for the three launch workflows.

## Build the desktop editions

The **Desktop release** GitHub Actions workflow builds the Windows installer and macOS archive for pull requests that change desktop code, packaged assets/dependencies or acceptance tests, and for manual runs. Pull requests validate the merge candidate and upload artifacts without publishing. Manual runs use the selected commit and upload artifacts by default. Only an explicit manual `publish_release=true` dispatch creates a GitHub prerelease after native validation succeeds.

The workflow installs the packaged application on Windows, Apple Silicon macOS, and Intel macOS, checks its bundled UI, and performs CPU media edits with real FFmpeg and isolated synthetic inputs. It does not sign/notarize binaries, click through trust dialogs, verify hardware acceleration, or prove long-recording performance. Record those checks separately.

The Mac installer requires Homebrew. It installs Python and FFmpeg, and on Intel also provisions Rust, CMake, pkgconf and OpenSSL for dependencies that currently build from source. The observed Intel CI installation compiled `cryptography` and `sentencepiece`; allow several minutes for a first installation. The installer detects the selected Python's architecture rather than assuming the terminal's architecture.

Set the repository Actions variable `VITE_SUPABASE_PUBLISHABLE_KEY` to the project's modern publishable key. No server or worker secrets belong in this workflow. Its default public inputs are API `https://autoclip-api-production.up.railway.app`, Supabase `https://ensljgpzjicdasoljrsj.supabase.co`, and website `https://autoclip-web-production-33387855.up.railway.app`. The workflow validates those inputs and packages the same connection settings used to build the UI. The reserved API address alone is not evidence that the API is live.

For a local Windows build after `npm run build:desktop`, supply a public workspace JSON containing only `api_origin`, `supabase_url`, `publishable_key`, and `website_url`:

```powershell
python packaging/build_release.py --output dist/desktop --workspace-config PATH_TO_PUBLIC_WORKSPACE_JSON
```

Outputs are `AutoClip-Windows-Setup.exe` and `AutoClip-macOS-Installer.zip`. Distribute verified artifacts from a specific commit with SHA-256 checksums. Never package account sessions, workspaces, media, `.env` files, or server/provider secrets.

## References

- [Bolt GitHub integration](https://support.bolt.new/integrations/git)
- [Supabase password authentication](https://supabase.com/docs/guides/auth/passwords)
- [Supabase private storage](https://supabase.com/docs/guides/storage/security/access-control)
- [Railway Docker builds](https://docs.railway.com/builds/dockerfiles)
- [Stripe subscription webhooks](https://docs.stripe.com/billing/subscriptions/webhooks)
- [GitHub workflow artifacts](https://docs.github.com/en/actions/how-tos/writing-workflows/choosing-what-your-workflow-does/storing-and-sharing-data-from-a-workflow)
