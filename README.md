# Email-Recruits

Emails new match results from FloWrestling for the recruits in `recruits.csv`. Runs Wednesday, Friday and Sunday mornings around 9 AM Eastern on GitHub Actions (`.github/workflows/daily.yml`); it can also be started by hand from the Actions tab.

## Editing the roster

`recruits.csv` is the only file to edit. One row per recruit:

```
group,name,profile_url
```

- `group`: `committed` or a class year (`2027`, `2028`, ...). It decides which section of the email he appears in.
- `profile_url`: his FloWrestling profile, `https://www.flowrestling.org/people/<id>-<name>`. Find it by searching his name on Flo under Athletes. Flo often splits one wrestler across duplicate profiles; put every profile that is his in this column, separated by spaces, with the main one first.
- A commitment: change his `group` to `committed`. Graduated or no longer tracked: delete the row.
- A row with no link is skipped.
- A newly added recruit gets his matches from the last 7 days in the next email.

`state.json` holds the matches already reported for each recruit. The workflow creates and updates it; don't edit it by hand.

## What Flo shows

Without a login Flo shows a wrestler's two newest events in full and locks the older ones. Each run reads those two, so no login is stored. If he wrestles a third event before the next run, the email names the event and says its results are locked.

## Secrets

Set under Settings > Secrets and variables > Actions:

- `EMAIL_SENDER`: Gmail address the email is sent from
- `EMAIL_PASSWORD`: Gmail app password for that address
- `EMAIL_RECEIVER`: address that gets the update
- `FIRECRAWL_API_KEY` (optional): if Flo refuses a direct request, the script reads the pages through Firecrawl with this key, one credit per profile per run (about 800 a month)

## Running locally

```
pip install -r requirements.txt
python main.py --dry-run   # prints the email and saves its HTML version to preview.html; sends nothing
```
