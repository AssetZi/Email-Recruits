# Email-Recruits

Emails new match results from pa-wrestling.com for the recruits in `recruits.csv`. Runs every morning around 9 AM Eastern on GitHub Actions (`.github/workflows/daily.yml`); it can also be started by hand from the Actions tab.

## Editing the roster

`recruits.csv` is the only file to edit. One row per recruit:

```
group,name,profile_url
```

- `group`: `committed` or a class year (`2027`, `2028`, ...). It decides which section of the email he appears in.
- `profile_url`: his career page, `https://www.pa-wrestling.com/hs/teams/<team>/athlete_stats.htm?id=<athlete id>`. The script finds the current season from there, so links never need updating for a new season or a transfer.
- A commitment: change his `group` to `committed`. Graduated or no longer tracked: delete the row.
- A newly added recruit gets his whole current season in the next email.

`state.json` holds the matches already reported for each recruit. The workflow creates and updates it; don't edit it by hand.

## Secrets

Set under Settings > Secrets and variables > Actions:

- `EMAIL_SENDER`: Gmail address the email is sent from
- `EMAIL_PASSWORD`: Gmail app password for that address
- `EMAIL_RECEIVER`: address that gets the update

## Running locally

```
pip install -r requirements.txt
python main.py --dry-run   # prints the email and saves its HTML version to preview.html; sends nothing
```
