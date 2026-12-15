# Unfollowr

Unfollowr runs in your GitHub repository and detects accounts that have stopped following you. It can unfollow them if you still follow them, keep a JSON history, and post a report in GitHub Issues. It uses Python and GitHub Actions with one dependency, PyYAML.

## Setup

1. Click **Use this template → Create a new repository** and choose **Private**. Keep Issues enabled under **Settings → General → Features**.
2. In your GitHub account, open **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**. Select your personal account as the resource owner, choose an expiration, and grant **Followers → Read and write** under account permissions. Choose **Public repositories** for repository access and leave repository permissions at their defaults. Unfollowr uses this token for your account's follow relationships. [Token setup](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token) · [Followers API permissions](https://docs.github.com/en/rest/users/followers#unfollow-a-user)
3. In the new repository, go to **Settings → Secrets and variables → Actions → New repository secret**. Name it **GH_TOKEN** and paste the token as the value. [GitHub Actions secrets](https://docs.github.com/en/actions/security-for-github-actions/security-guides/using-secrets-in-github-actions)
4. Open **Actions → Unfollowr → Run workflow**, select the default branch, and run it. The first successful run saves your baseline and prints an initialization message. Future runs use the saved baseline automatically.

To distribute this repository as a template, publish a clean copy with the original JSON files, then enable **Settings → General → Template repository**. [GitHub template setup](https://docs.github.com/en/repositories/creating-and-managing-repositories/creating-a-template-repository)

## How it works

The workflow is scheduled daily at **03:30 UTC (09:00 IST)** and supports manual runs on the default branch. GitHub can delay or drop scheduled runs during periods of heavy load. [Scheduled and manual workflow events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

Unfollowr associates the snapshot in `data/followers.json` with the authenticated user's ID. It reads both paginated lists before taking action and compares follower IDs across snapshots, so username changes and accounts that never followed you do not trigger unfollows. Before each unfollow, it verifies the target account and rechecks the relationship in both directions. GitHub exposes these checks and the unfollow as separate username-based requests, so a change between calls is still possible. A follow and unfollow that both happen between snapshots may go unobserved.

The workflow commits pending events to `data/history.json` before making changes and records the outcomes afterward. Failed or blocked events stay pending for the next run. If an unfollow succeeds before a runner interruption, a later run sees that you're already no longer following the account and skips the delete. Scheduled and manual runs share a concurrency group. [GitHub Actions concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)

## Configuration

Edit `config.yml` on the default branch.

| Setting | Default | Behavior |
| --- | --- | --- |
| `auto_unfollow` | `true` | Allows automatic unfollows. Set to `false` to keep collecting and reporting events while holding eligible actions. |
| `dry_run` | `false` | Prints proposed actions and preserves pending events. Snapshots, history, and enabled issue reports are still updated. |
| `notifications.github_issue` | `true` | Creates a report when unfollowers are detected and updates it when their recorded outcomes change. |
| `whitelist` | `[]` | Case-insensitive GitHub usernames without `@`, for example `[octocat]`. Resolved IDs are remembered across renames. An unresolved name without a remembered ID blocks automatic unfollows while actions are pending. |
| `safety.max_unfollows_per_run` | `20` | If the number of eligible pending actions exceeds this limit, all stay pending. A value of `0` blocks all automatic unfollows. |

Pending events can become eligible on a later run when you turn off dry run, re-enable unfollows, or remove an account from the whitelist.

## Example report

**Unfollowr Report — 2026-12-15**

Execution timestamp (UTC) 2026-12-15T03:30:00.000000+00:00

Followers lost: 3

Automatically unfollowed: 2

Skipped: 1

| User | Action |
| --- | --- |
| [@example-user-1](https://github.com/example-user-1) | Unfollowed |
| [@example-user-2](https://github.com/example-user-2) | Unfollowed |
| [@example-user-3](https://github.com/example-user-3) | Whitelisted |

Reports include failure details when applicable. A retry reuses the matching issue. Runs with no new unfollowers or report changes create no issues. Issue notifications depend on your repository subscription and GitHub notification settings. Email delivery varies with those settings. [GitHub notification settings](https://docs.github.com/en/account-and-profile/managing-subscriptions-and-notifications-on-github/setting-up-notifications/configuring-notifications)

## Troubleshooting

- **Missing token or HTTP 401/403.** Check that `GH_TOKEN` exists and that the fine-grained token is valid and has **Followers: Read and write**. For a repository operation failure, check repository or organization Actions policies.
- **Failed push.** The Actions token needs permission to push to the default branch. Rulesets or branch protection can block it. If the branch advanced during a run, retry from **Actions** to use the latest snapshot.
- **Issue creation failed.** Enable Issues, then retry. Action outcomes are saved before reports are sent.
- **Rate limit or temporary outage.** Unfollowr retries transient reads and relationship writes with bounded backoff, honoring rate-limit delays when they fit its retry window. For longer rate limits, wait for GitHub's limit to reset before rerunning. [REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
- **Safety limit exceeded.** Review the pending entries and the configured whitelist. The workflow holds the whole eligible batch until the count is within the limit.
- **Corrupt or missing state.** Restore both JSON files from the same known-good commit and rerun.
- **Changing GitHub accounts.** Disable the workflow, archive any history you want to retain, then restore both JSON files to their original template contents in the same commit. Replace `GH_TOKEN`, re-enable the workflow, and manually initialize the new account.

## Security, privacy, and usage

Use a private repository because snapshots, reports, Git history, and workflow logs can contain account activity. Keep your PAT only in the Actions secret and restrict repository write access to collaborators you trust. The built-in `GITHUB_TOKEN` handles the state commits and report issues with `contents: write` and `issues: write`. [GitHub Actions token permissions](https://docs.github.com/en/actions/tutorials/authenticate-with-github_token)

The workflow uses a standard Linux runner. Private repository runs draw from the account's included Actions allowance. Check **Settings → Billing and licensing** for your plan's usage, allowance, and spending controls. Public repositories can use standard runners for free, and GitHub automatically disables their scheduled workflows after 60 days of repository inactivity. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) · [Scheduling limits](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

To stop automation, open **Actions → Unfollowr → … → Disable workflow** and cancel any in-progress run if needed. Remove the repository secret and revoke its PAT if you are retiring the setup.

## Development

With Python installed, run:

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

The tests mock GitHub requests and require no credentials. Unfollowr is released under the [MIT License](LICENSE).
