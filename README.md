# Unfollowr

Automatically unfollow GitHub users who unfollow you. Powered by Python and GitHub Actions, with no external hosting or database required.

## Features

- Tracks followers and detects unfollows daily.
- Automatically unfollows users who unfollow you.
- Reports unfollowers through GitHub Issues.
- Supports whitelisting and dry-run mode.
- Maintains follower history in JSON files.

## Setup

1. Click **Use this template → Create a new repository** and set visibility to **Private**.
2. Generate a [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new) with:
   - **Resource owner:** Your personal account
   - **Repository access:** Public repositories
   - **Account permissions:** Followers → Read and write
3. Go to **Settings → Secrets and variables → Actions → New repository secret**.
4. Create a secret named `GH_TOKEN` and paste your token.
5. Go to **Actions → Unfollowr → Run workflow**.

That's it. Unfollowr runs automatically every day at **03:30 UTC (09:00 IST)**.

## How it works

The first run saves your current followers. Subsequent runs compare your followers against the saved list, detect unfollowers, and unfollow them if you still follow them.

Accounts that never followed you are unaffected.

## Configuration

Edit `config.yml` to customize the automation.

| Setting | Default | Description |
|---|---|---|
| `auto_unfollow` | `true` | Enable automatic unfollowing |
| `dry_run` | `false` | Preview actions without unfollowing |
| `notifications.github_issue` | `true` | Enable GitHub Issue reports |
| `whitelist` | `[]` | Accounts to never unfollow |
| `safety.max_unfollows_per_run` | `20` | Maximum eligible unfollows before the batch is blocked |

Pending unfollows are retained for future runs.

## Example report

**Unfollowr Report — 2026-12-15**

Followers lost: 3 | Unfollowed: 2 | Skipped: 1

| User | Action |
|---|---|
| @example-user-1 | Unfollowed |
| @example-user-2 | Unfollowed |
| @example-user-3 | Whitelisted |

Reports are created only when there are new unfollowers or changes to previous results. Notifications depend on your GitHub notification settings.

## Development

```bash
git clone https://github.com/manavdhamecha77/Unfollowr.git
cd Unfollowr
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

All tests use mocked API requests and require no credentials.

## Notes

- Keep your personal repository private to protect follower data.
- Renew your access token before it expires.
- Scheduled workflows may occasionally be delayed by GitHub.
- GitHub Actions usage is subject to your account's included allowance.
- Disable the workflow from the Actions tab to stop automation.

## License

[MIT](LICENSE)