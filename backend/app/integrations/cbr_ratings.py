"""Read the public CBR rating repository by issue ISIN, without broker credentials."""
from collections import defaultdict
from datetime import datetime
import re

import httpx

BASE = "https://ratings.cbr.ru"
AGENCIES = {'АКРА (АО)': 'acra', 'АО "Эксперт РА"': 'expert', 'ООО "НКР"': 'ncr', 'ООО "НРА"': 'nra'}
SCALES = {'acra': '{}(RU)', 'expert': 'ru{}', 'ncr': '{}.ru', 'nra': '{}|ru|'}
GRADES = ("AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-",
          "BB+", "BB", "BB-", "B+", "B", "B-", "CCC", "CC", "C")
MAX_AGE_DAYS = 365


class RatingError(Exception):
    """Only fixed local error codes, never the upstream response or session."""


def parse_ratings(data, isin, inn, today):
    if not isinstance(data, dict):
        raise RatingError("rating_unavailable")
    if data.get("captchaResult") is False:
        raise RatingError("rating_manual")
    rows = data.get("itemList")
    if (not isinstance(rows, list) or type(data.get("itemCount")) is not int or
            data["itemCount"] != len(rows) or data.get("pageCount") not in (0, 1)
            or (rows and (data["pageCount"] != 1 or data.get("pageNumber") != 1))):
        raise RatingError("rating_incomplete")
    groups = defaultdict(list)
    for row in rows:
        if (not isinstance(row, dict) or row.get("isin") != isin or row.get("inn") != inn
                or not str(row.get("objectType")).startswith("TBND ")):
            raise RatingError("rating_identity")
        name = str(row.get("kraName")).replace("«", '"').replace("»", '"')
        if name not in AGENCIES:
            continue
        try:
            published = datetime.strptime(row["releaseDate"], "%d.%m.%Y").date()
        except (KeyError, ValueError, TypeError):
            raise RatingError("rating_incomplete") from None
        if published > today:
            raise RatingError("rating_incomplete")
        groups[AGENCIES[name]].append((published, row))

    result = {}
    for agency, history in groups.items():
        latest = max(d for d, _ in history)
        current = [r for d, r in history if d == latest]
        actions = {str(r.get("ratingAction")).split(" ", 1)[0] for r in current}
        withdrawn = any(re.search(r"\bWD\b", str(r.get("ratingAction"))) for r in current)
        values = {str(r.get("ratingValue")) for r in current}
        levels = {SCALES[agency].format(level): level for level in GRADES}
        if withdrawn:
            result[agency] = {"error": "rating_withdrawn"}
        elif len(current) != 1 or not actions <= {"NW", "AF", "UP", "DG"} or not values <= levels.keys():
            result[agency] = {"error": "rating_unverified"}
        elif (today - latest).days > MAX_AGE_DAYS:
            result[agency] = {"error": "rating_old"}
        else:
            value = current[0]["ratingValue"]
            result[agency] = dict(agency=agency, value=value, level=levels[value], published=latest.isoformat())
    return result


def lookup(client, isin, inn, today):
    if not re.fullmatch(r"RU[A-Z0-9]{9}[0-9]", isin) or not re.fullmatch(r"[0-9]{10}", inn):
        raise RatingError("rating_identity")
    # Use the normal CSRF protection of a new anonymous public search form.
    # No browser session, captcha handling or authenticated brokerage endpoints.
    home = client.get("/")
    if home.status_code in (403, 429) or re.search(r"""<input[^>]*(?:name|id)=["']captcha""", home.text, re.I):
        raise RatingError("rating_manual")
    token = re.search(r"""['"]bitrix_sessid['"]\s*:\s*['"]([a-f0-9]{32})['"]""", home.text)
    if home.status_code != 200 or not token or 'name="prrForm"' not in home.text:
        raise RatingError("rating_unavailable")
    fields = dict(formSearh="quick", isin=isin, dateFrom="", dateTo="", inn="", koNumber="", ratingName="")
    response = client.post("/bitrix/services/main/ajax.php",
                           params={"mode": "ajax", "c": "prr.form", "action": "searchRating"},
                           data={"sessid": token[1], **{f"fields[{k}]": v for k, v in fields.items()}},
                           headers={"Origin": BASE, "Referer": BASE + "/"})
    if response.status_code in (403, 429):
        raise RatingError("rating_manual")
    if (response.status_code != 200 or "application/json" not in response.headers.get("content-type", "")
            or len(response.content) > 1_000_000):
        raise RatingError("rating_unavailable")
    payload = response.json()
    if (isinstance(payload, dict) and payload.get("status") == "error" and payload.get("data") is None
            and payload.get("errors") == [{"message": "Array", "code": 0, "customData": None}]):
        # Observed on individual ISINs. This does not establish that the issue is unrated.
        raise RatingError("rating_no_result")
    if not isinstance(payload, dict) or payload.get("status") != "success" or payload.get("errors"):
        raise RatingError("rating_unavailable")
    return parse_ratings(payload.get("data"), isin, inn, today)


def public_client():
    return httpx.Client(base_url=BASE, timeout=httpx.Timeout(12, connect=5),
                        trust_env=False, follow_redirects=False)
