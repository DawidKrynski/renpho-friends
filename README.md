# renpho-friends

Read your own Renpho scale data from the Renpho Health cloud **without logging in
to your main account**, by using the in-app "friends" feature from a second
account.

Single Python file, standard library only, plus the `openssl` binary for AES.

## The problem

Renpho Health keeps one active session per account. Every scripted login to
`cloud.renpho.com` with your main account invalidates the token of the phone
app, so the app logs you out. Any integration that polls the API (sync to
another service, dashboards, home automation) keeps kicking the phone out.

## The idea

1. Create a second, "technical" Renpho account with a normal email + password.
2. In the Renpho app, add the technical account as a **friend** of your main
   account (and accept the request), so it can see your measurements.
3. The script logs in only as the technical account and reads your data
   through the `friend/*` endpoints. The phone stays logged in to the main
   account.

## Requirements

- Python 3.8+
- `openssl` in `PATH`
- Technical account credentials in environment variables, or in a
  `KEY=VALUE` file passed with `--env-file`:

```bash
export RENPHO_EMAIL='technical-account@example.com'
export RENPHO_PASSWORD='...'
```

The session (token, user id and a random device id generated on first run) is
stored in `${XDG_STATE_HOME:-~/.local/state}/renpho-friends/session.json`
(mode 600). Override the path with `RENPHO_SESSION_FILE`.

## Usage

```bash
./renpho.py login                     # log in, store the session
./renpho.py friends                   # friends + weight summary + trend (JSON lines)
./renpho.py friends --param bodyfat   # trend of another parameter
./renpho.py friend-data               # the friend's measurements as one JSON document
./renpho.py friend-data --friend <userId> --time-type WEEK --weight-only
./renpho.py friend-data --end-time 1767225600   # window ending at this time (unix seconds)

# Endpoints of the logged-in (technical) account itself:
./renpho.py me                        # account details
./renpho.py devices                   # devices + measurement table names
./renpho.py family                    # family members
./renpho.py measure [--bodycomp]      # own measurements
./renpho.py raw ENDPOINT 'JSON'       # any encrypted POST, prints decrypted data
./renpho.py raw RenphoHealth/centerUser/queryFamilyMemberList '{}'
```

The token is cached. On an API error the script logs in once more and retries.
HTTP redirects are rejected so session headers and login data stay at the
requested API endpoint. Offline regression tests: `python3 -m unittest -v`.

### `friend-data` output

```json
{
  "friendId": "1234567890123456789",
  "timeType": "MONTH",
  "records": [
    {"day": "2026-01-02", "timeStamp": 1767340800, "weight": 80.4},
    {"day": "2026-01-03", "timeStamp": 1767427200, "weight": 80.1,
     "bodyfat": 21.3, "water": 56.2, "muscle": 59.8, "bone": 3.1,
     "visfat": 9, "bmr": 1750, "bmi": 24.8}
  ]
}
```

- One record per day (`day` is the day in the requested time zone,
  `timeStamp` is unix seconds).
- Body composition fields are present only on days when the scale measured
  them. `friend-data` calls `trendV2` once per parameter and merges by day;
  `--weight-only` skips those calls.
- If the technical account has exactly one friend, `--friend` is optional.

## API reference

Base URL: `https://cloud.renpho.com`. Every request is a `POST` with the body
`{"encryptData": "<base64>"}`. Responses carry `code`, `msg` and `data`;
`data` is encrypted the same way.

### Encryption

- AES-128-ECB, PKCS#7 padding, base64.
- Key: `ed*wijdi$h6fe3ew` (the app's built-in key, unchanged since app 6.x and
  already published in other open source Renpho clients).
- Success codes: `0`, `101`, `200`, `20000`.

### Required headers

Without the full set of app headers the server answers
`-114 "Decryption failed"` even when the body is encrypted correctly (and in
some cases `104 wrong user name or password` on login):

| header | example |
|---|---|
| `appVersion` | `7.10.1` |
| `platform` | `android` |
| `systemVersion` | `14` |
| `phone` | `sdk_gphone64_x86_64` |
| `language`, `languageCode` | `en` |
| `area` / `userArea` | `US` / empty |
| `timeZone` | `+1` (local UTC offset in hours) |
| `zoneId` | `Europe/Berlin` |
| `devId` | 32 hex chars, random per installation |
| `TRACE_UUID` | `1` |
| `token`, `userId` | after login |

### Login

`renpho-aggregation/user/login`

```json
{
  "questionnaire": {},
  "login": {"areaCode": "US", "email": "...", "password": "...",
            "appRevision": "7.10.1", "cellphoneType": "sdk_gphone64_x86_64",
            "systemType": "14", "platform": "android"},
  "bindingList": {"deviceTypes": ["00001", "00002", "..."]}
}
```

Decrypted `data.login` contains `token` and `id` (user id).

### Friend endpoints

| endpoint | payload | returns |
|---|---|---|
| `RenphoHealth/app/friend/friendsList` | `{"userId": "<my id>", "pageNum": 1, "pageSize": 50}` | `list` of friends (`userId`, `accountName`, `email`, `createTime`) |
| `RenphoHealth/app/friend/measure/has` | `{"rhFriendIds": "<friend id>", "timeZone": 1}` | days on which the friend weighed in |
| `RenphoHealth/app/friend/measure/model` | `{"rhFriendId": "<friend id>", "param": "weight"}` | min / max / average / current value of the parameter |
| `RenphoHealth/app/friend/measure/trendV2` | `{"rhFriendId": "<friend id>", "timeZone": 1, "param": "weight", "sourceDataType": "", "timeType": "WEEK", "endTime": 0}` | `list` of daily points: `groupDay`, `timeStamp`, `value` |

- `param`: `weight`, `bodyfat`, `water`, `muscle`, `bone`, `visfat`, `bmr`, `bmi`.
- `timeType`: `WEEK`, `MONTH`.
- `endTime`: unix seconds, end of the window; `0` means "now". Move it back to
  page through older data.
- `timeZone`: UTC offset in whole hours; decides how points are grouped into days.

### Own-account endpoints

| endpoint | payload | returns |
|---|---|---|
| `renpho-aggregation/device/count` | `{"deviceTypes": []}` | devices per category, `tableName` of the measurement shard |
| `RenphoHealth/centerUser/queryFamilyMemberList` | `{}` | family members |
| `RenphoHealth/scale/queryAllMeasureDataList` | `{"pageNum": 1, "pageSize": 50, "userIds": ["<id>"], "tableName": "measurements_info_<id % 24>"}` | scale measurements |
| `RenphoHealth/scale/queryBodyCompositionMeasureData` | same as above | body composition measurements |

## Limitations

- **One point per day.** The friend trend returns one value per day: the last
  weigh-in of that day. Earlier weigh-ins on the same day are not available
  through the friend API.
- **Body composition only when measured.** Fat, water, muscle and the rest
  appear only on days when the scale actually measured them (bare feet on the
  electrodes); otherwise the day has weight only.
- **The technical account needs a password.** An account created with
  "Sign in with Google" (or another social login) has no password and cannot
  log in through this API. Register the technical account with email + password.
- **Unofficial API.** Reverse engineered from the Android app. Renpho can
  change the key, headers or endpoints at any time and this will stop working.
  `-114` on login usually means the app headers or version need updating.
- Only use it with your own data and accounts. No warranty, see `LICENSE`.

## License

MIT
