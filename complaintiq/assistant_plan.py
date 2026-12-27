"""Conservative request-derived constraints for the existing assistant tools."""

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import Literal

from .assistant_tools import TOOLS, validate_arguments
from .serving_analytics import END, START, Dimension, Scope
from .warehouse import CHANNELS, PRODUCTS, STATES


class Denominator(StrEnum):
    observed_period = "observed_period"
    scoped_complaints = "scoped_complaints"
    known_responses = "known_responses"


@dataclass(frozen=True)
class MetricIntent:
    tool: str
    scope: Scope
    denominator: Denominator
    periods: tuple[date, ...] = ()
    dimension: Dimension | None = None
    limit: int | None = None
    grain: Literal["daily", "monthly"] | None = None
    order: Literal["lowest_rate", "most_untimely"] | None = None
    direction: Literal["highest", "lowest"] | None = None

    def arguments(self):
        fields = {key: getattr(self, key) for key in ("dimension", "limit", "grain", "order", "direction")
                  if getattr(self, key) is not None}
        data = self.scope.model_dump(mode="json", exclude_none=True) | fields
        return validate_arguments(TOOLS[self.tool][0], data)


@dataclass(frozen=True)
class QueryIntent:
    metrics: tuple[MetricIntent, ...] = ()
    knowledge: bool = False
    unresolved: tuple[str, ...] = ()
    outside_snapshot: bool = False

    def plan(self):
        unique = {}
        for item in self.metrics:
            args = item.arguments()
            unique[item.tool, args.model_dump_json()] = (item.tool, args)
        return list(unique.values()) + ([("search_knowledge", TOOLS["search_knowledge"][0]())] if self.knowledge else [])


MONTHS = {month.casefold(): index for index, month in enumerate(calendar.month_name) if month}
MONTH_WORDS = re.compile(r"\b(" + "|".join(MONTHS) + r")\b", re.I)
MONTH = "(?:" + "|".join(MONTHS) + ")"
MONTH_YEAR = rf"(?P<month>{MONTH})(?:\s+(?P<year>\d{{4}}))?"
DATE_TOKEN = re.compile(
    rf"\b(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})\b|"
    rf"\b(?P<month_a>{MONTH})\s+(?P<day_a>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<year_a>\d{{4}}))?\b|"
    rf"\b(?P<day_b>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<month_b>{MONTH})(?:\s+(?P<year_b>\d{{4}}))?\b",
    re.I,
)
EDGE_DAYS = re.compile(rf"\b(?P<edge>first|last)\s+(?P<days>\d{{1,2}}|[a-z]+)\s+days?\s+of\s+{MONTH_YEAR}\b", re.I)
BOUNDARY = re.compile(r"\b(on or before|on or after|at or before|at or after|before|after|since|through|until|"
                      r"from|starting(?: on)?|ending(?: on)?|between|on)\s*$", re.I)
TEMPORAL_MODIFIER = re.compile(r"\b(?:(?:first|last)\s+(?:[\w-]+\s+)?days?|next|previous|earlier|later|before|after|until|since|through|"
                               r"between|within|starting|ending|weekdays?|weekends?|weeks?|quarters?|halves?|half|"
                               r"business days?|working days?|beginning|end of|day of)\b", re.I)
COMPARE = re.compile(r"\b(?:compar\w*|versus|vs\.?|change|growth|month.over.month)\b", re.I)
CLAUSES = re.compile(r";|\b(?:and\s+)?(?:also|separately)\b|\band\s+(?=(?:explain|what|how many|give|show|audit)\b)", re.I)
UNRESOLVED_DATE = re.compile(r"\b(?:then|that (?:day|month|period|quarter|year)|(?:last|next|same|this) (?:day|month|quarter|year))\b", re.I)
KNOWLEDGE = re.compile(r"\b(?:interpret\w*|limitation\w*|caveats?|representativ\w*|calibrat\w*|classifier|classification model|prevalence|population.adjusted|misconduct|"
                       r"what does .{1,55} mean|how is .{1,55} calculated|define|definition)\b", re.I)
QUALITY = re.compile(r"\b(?:data quality|missing\s+(?:a\s+)?(?:states?|state information|(?:submission\s+)?channels?|geo\w*|identifiers?)|"
                     r"(?:states?|(?:submission\s+)?channels?)\s+(?:is\s+|are\s+)?missing|blank\s+(?:states?|channels?)|duplicate ids?)\b", re.I)
KPI = re.compile(r"\b(?:kpis?|complaint (?:counts?|totals?|volumes?)|(?:how many|number of|count of|total) (?:\w+ ){0,3}complaints?|"
                 r"(?:timely|untimely|late|unknown) responses?|timel\w* (?:response )?(?:rate|percentage))\b", re.I)
RANK = re.compile(r"\b(?:top|bottom|rank\w*|distribution|by|which|highest|lowest|most|least|fewest)\b", re.I)
VOLUME = re.compile(r"\b(?:complaints?|volume|distribution|top|rank\w*)\b", re.I)
RESPONSE = re.compile(r"\b(?:timely|untimely|late|timeliness)\b", re.I)
NUMBER = {word: index for index, word in enumerate("one two three four five six seven eight nine ten".split(), 1)}
LIMIT_VALUE = r"(?:-?\d+|" + "|".join(NUMBER) + ")"
LIMIT = re.compile(rf"\b(?:top|bottom|first|last|highest|lowest|list|the|limit(?:ed)? to)\s+({LIMIT_VALUE})\b", re.I)
LOW = re.compile(r"\b(?:bottom|fewest|lowest|least|ascending|smallest)\b", re.I)
HIGH = re.compile(r"\b(?:top|most|highest|descending|largest)\b", re.I)
STATE_CODE = re.compile(r"\(([A-Z]{2})\)|\b(?i:for|in|state)\s+([A-Z]{2})\b")
UNSUPPORTED_SCOPE = re.compile(r"\b(?:except|excluding|exclude|without|per capita|population.adjusted|forecast|predict next|"
                               r"company|companies|zip codes?|cities|fraud|narratives?|demographics|resolved complaints)\b", re.I)
STATE_NAMES = dict(zip(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
    "Alabama,Alaska,Arizona,Arkansas,California,Colorado,Connecticut,Delaware,District of Columbia,Florida,Georgia,Hawaii,Idaho,Illinois,Indiana,Iowa,Kansas,Kentucky,Louisiana,Maine,Maryland,Massachusetts,Michigan,Minnesota,Mississippi,Missouri,Montana,Nebraska,Nevada,New Hampshire,New Jersey,New Mexico,New York,North Carolina,North Dakota,Ohio,Oklahoma,Oregon,Pennsylvania,Rhode Island,South Carolina,South Dakota,Tennessee,Texas,Utah,Vermont,Virginia,Washington,West Virginia,Wisconsin,Wyoming".casefold().split(","),
))


def _next_month(start):
    return start.replace(day=calendar.monthrange(start.year, start.month)[1]) + timedelta(days=1)


def _date_token(match):
    if match["iso"]:
        return date.fromisoformat(match["iso"])
    month = match["month_a"] or match["month_b"]
    day = match["day_a"] or match["day_b"]
    year = match["year_a"] or match["year_b"] or START.year
    return date(int(year), MONTHS[month.casefold()], int(day))


def _window(text):
    if re.search(r"\b\d{1,4}/\d{1,2}(?:/\d{2,4})?\b", text):
        raise ValueError("Use ISO dates or spell out the month to avoid an ambiguous date.")
    if re.search(rf"\b(?:last|this|next|previous)\s+{MONTH}\b", text, re.I):
        raise ValueError("Specify an absolute month and year from the snapshot.")
    edge = EDGE_DAYS.search(text)
    explicit = list(DATE_TOKEN.finditer(text))
    if edge:
        if explicit or TEMPORAL_MODIFIER.search(text[:edge.start()] + " " + text[edge.end():]):
            raise ValueError("Use one date window per metric.")
        start = date(int(edge["year"] or START.year), MONTHS[edge["month"].casefold()], 1)
        end = _next_month(start)
        token = edge["days"].casefold()
        count = int(token) if token.isdecimal() else NUMBER.get(token, 0)
        if not 1 <= count <= (end - start).days:
            raise ValueError("Specify a day count that fits inside the requested month.")
        duration = timedelta(days=count)
        return ((start, start + duration) if edge["edge"].casefold() == "first" else (end - duration, end)), ()

    if explicit:
        if len(explicit) > 2:
            raise ValueError("Use one date window per metric.")
        dates = [_date_token(match) for match in explicit]
        prefix = text[:explicit[0].start()]
        suffix = text[explicit[-1].end():]
        operator = BOUNDARY.search(prefix)
        op = operator[0].strip().casefold() if operator else None
        if (TEMPORAL_MODIFIER.search(prefix[:operator.start()] if operator else prefix)
                or TEMPORAL_MODIFIER.search(suffix)
                or re.match(r"\s*(?:[-–—]|and\s+)\s*(?:\d|" + MONTH + r"\b)", suffix, re.I)):
            raise ValueError("Please specify a single date or an explicit receipt-date range.")
        if len(dates) == 2:
            connector = " ".join(text[explicit[0].end():explicit[1].start()].casefold().split())
            inclusive = connector in {"through", "to"} and op in {None, "from"}
            inclusive |= connector == "and" and op == "between"
            exclusive = connector in {"until", "to before"} and op in {None, "from"}
            if not (inclusive or exclusive):
                raise ValueError("Specify a range with 'through' (inclusive) or 'until' (exclusive).")
            if re.match(r"\s*\(?exclusive\b", suffix, re.I):
                inclusive = False
            elif re.match(r"\s*\(?inclusive\b", suffix, re.I):
                inclusive = True
            return (dates[0], dates[1] + timedelta(days=int(inclusive))), ()
        day, = dates
        tomorrow = day + timedelta(days=1)
        if op in {"before", "until"}:
            return (START, day), ()
        if op in {"on or before", "at or before", "through", "ending on", "ending"}:
            return (START, tomorrow), ()
        if op == "after":
            return (tomorrow, END), ()
        if op in {"on or after", "at or after", "since", "from", "starting", "starting on"}:
            return (day, END), ()
        if op == "between" or re.match(r"\s*\(?exclusive\b", suffix, re.I):
            raise ValueError("Specify both endpoints of the requested range.")
        return (day, tomorrow), ()

    months = sorted({MONTHS[m.casefold()] for m in MONTH_WORDS.findall(text)
                     if m != "may" or re.search(r"\b(?:in|for|from|between|compare|calendar) may\b|\bmay 20\d{2}\b", text, re.I)})
    if months:
        month_range = re.search(rf"\b(?:between\s+{MONTH}(?:\s+\d{{4}})?\s+and|(?:from\s+)?{MONTH}(?:\s+\d{{4}})?\s+(?:to|through))\s+{MONTH}\b", text, re.I)
        remaining = text[:month_range.start()] + " " + text[month_range.end():] if month_range else text
        if TEMPORAL_MODIFIER.search(remaining):
            raise ValueError("Specify the exact receipt dates in ISO format for a partial month.")
        if not month_range and months[-1] - months[0] + 1 != len(months):
            raise ValueError("Specify consecutive months for a month-over-month comparison.")
        starts = tuple(date(START.year, month, 1) for month in months)
        if month_range and len(starts) > 1:
            ordered = [MONTHS[value.casefold()] for value in MONTH_WORDS.findall(month_range[0])]
            if ordered != sorted(ordered):
                raise ValueError("Specify months in chronological order.")
            starts = tuple(date(START.year, month, 1) for month in range(ordered[0], ordered[-1] + 1))
        return (starts[0], _next_month(starts[-1])), starts
    if TEMPORAL_MODIFIER.search(text):
        raise ValueError("Specify an absolute receipt-date range.")
    return None, ()


def _filters(text):
    filters = {}
    state_candidates = {left or right for left, right in STATE_CODE.findall(text)}
    if state_candidates - STATES:
        raise ValueError("Specify a supported two-letter state code.")
    states = state_candidates
    matches = []
    for code, label in sorted(STATE_NAMES.items(), key=lambda pair: -len(pair[1])):
        if re.search(rf"\b{re.escape(label)}\b", text, re.I) and not any(label in full for full in matches):
            states.add(code)
            matches.append(label)
    for candidate in re.findall(r"\b(?:for|in)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b", text):
        if (candidate.casefold() not in MONTHS and candidate.casefold() not in matches
                and candidate.casefold() not in {"calendar", "calendar june", "calendar july", "calendar may"}
                and not any(candidate.casefold() in label.casefold() for label in (*PRODUCTS, *CHANNELS))
                and not candidate.startswith("Calendar ")):
            raise ValueError("Specify a supported state, product, channel, or receipt period.")
    groups = [("state", states)]
    for key, aliases in (("product", PRODUCTS), ("submission_channel", CHANNELS)):
        names = [(label.casefold(), code) for label, code in aliases.items()] + [(code.casefold(), code) for code in set(aliases.values())]
        found = []
        for label, code in sorted(names, key=lambda pair: -len(pair[0])):
            if re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text, re.I) and not any(label in full for full, _ in found):
                found.append((label, code))
        groups.append((key, {code for _, code in found}))
    for key, values in groups:
        if len(values) > 1:
            raise ValueError("Specify one filter value per dimension.")
        if values:
            filters[key] = values.pop()
    if re.search(r"\bOTHER\b", text) and not re.search(r"\b(?:other than|other personal)\b", text, re.I):
        fields = [key for key, pattern in (("product", r"\bproduct\s+OTHER\b|\bOTHER\s+product\b"),
                  ("submission_channel", r"\bchannel\s+OTHER\b|\bOTHER\s+channel\b")) if re.search(pattern, text)]
        if len(fields) != 1 or fields[0] in filters:
            raise ValueError("Specify whether OTHER is a product or a submission channel filter.")
        filters[fields[0]] = "OTHER"
    for field, label in (("state", "state"), ("submission_channel", r"(?:submission )?channel")):
        if re.search(rf"\b(?:only|among)\s+(?:the\s+)?(?:records|complaints)\s+with\s+(?:a\s+)?(?:missing|unknown)\s+{label}\b", text, re.I):
            if field in filters:
                raise ValueError("Choose either a known category or the missing category.")
            filters[field] = "MISSING"
    return filters


def _dimension(text):
    lead = rf"(?:(?:by|which)|(?:top|bottom|highest|lowest)\s+{LIMIT_VALUE})"
    dimensions = [dimension for dimension, pattern in ((Dimension.state, rf"\b(?:{lead} state|states)\b"),
                  (Dimension.submission_channel, rf"\b(?:{lead} (?:submission )?channel|channels)\b"),
                  (Dimension.product, rf"\b(?:{lead} product|products|product groups)\b")) if re.search(pattern, text, re.I)]
    if len(dimensions) > 1:
        raise ValueError("Specify one grouping dimension per ranking.")
    return dimensions[0] if dimensions else None


def _tool(text, periods):
    if QUALITY.search(text):
        return "data_quality", Denominator.scoped_complaints, {}
    if (COMPARE.search(text) and (KPI.search(text) or periods)) or re.search(r"\b(?:daily|monthly) (?:trend|complaints|complaint volume)\b", text, re.I):
        if COMPARE.search(text) and len(periods) < 2:
            raise ValueError("Specify the full months to compare.")
        if RESPONSE.search(text):
            raise ValueError("Request response rates for a specific period, or compare monthly complaint volumes.")
        grain = "daily" if re.search(r"\bdaily\b", text, re.I) else "monthly"
        return "complaint_trends", Denominator.observed_period, {"grain": grain}
    dimension = _dimension(text) if RANK.search(text) else None
    if dimension and (RESPONSE.search(text) or VOLUME.search(text)):
        limits = {NUMBER.get(match[1].casefold()) or int(match[1]) for match in LIMIT.finditer(text)}
        if len(limits) > 1 or re.search(
            r"\b(?:top|bottom|limit(?:ed)? to)\s+(?:zero|eleven|twelve|\w+teen|twenty|thirty|forty|fifty|sixty|"
            r"seventy|eighty|ninety|hundred|all|\d+\.\d+)\b", text, re.I
        ):
            raise ValueError("Specify one ranking limit between one and ten.")
        limit = next(iter(limits), 5)
        if not 1 <= limit <= 10:
            raise ValueError("Request between one and ten ranking rows.")
        group = {"dimension": dimension, "limit": limit}
        if LOW.search(text) and HIGH.search(text):
            raise ValueError("Specify one ranking direction per metric.")
        if RESPONSE.search(text):
            untimely = bool(re.search(r"\b(?:untimely|late)\b", text, re.I))
            if (untimely and LOW.search(text)) or (not untimely and re.search(r"\b(?:highest|best|most)\b", text, re.I)):
                raise ValueError("Supported rankings are lowest timely rate and most untimely responses.")
            if untimely:
                return "response_performance", Denominator.scoped_complaints, group | {"order": "most_untimely"}
            return "response_performance", Denominator.known_responses, group | {"order": "lowest_rate"}
        return "distributions", Denominator.scoped_complaints, group | {"direction": "lowest" if LOW.search(text) else "highest"}
    if KPI.search(text):
        denominator = Denominator.known_responses if RESPONSE.search(text) else Denominator.scoped_complaints
        return "executive_kpis", denominator, {}
    return None


def interpret(question):
    metrics, unresolved = [], []
    knowledge = outside = False
    inherited = None
    for clause in CLAUSES.split(question):
        if not clause.strip():
            continue
        documentation = bool(KNOWLEDGE.search(clause)) and not (
            QUALITY.search(clause) or re.search(r"\bkpis?\b", clause, re.I))
        if documentation and not re.search(r"\b(?:give|show|list|rank)\b.*\b(?:total|count|volume)\b", clause, re.I):
            knowledge = True
            continue
        comparison = COMPARE.search(clause) and (MONTH_WORDS.search(clause) or DATE_TOKEN.search(clause))
        if not (KPI.search(clause) or QUALITY.search(clause) or VOLUME.search(clause) or RESPONSE.search(clause) or comparison):
            continue
        try:
            window, periods = _window(clause)
            selected = _tool(clause, periods)
            if not selected:
                if re.search(r"\b(?:date|period|month|rates?|counts?|complaints?)\b", clause, re.I):
                    unresolved.append("Specify the complaint metric or grouping you want.")
                continue
            if UNSUPPORTED_SCOPE.search(clause):
                raise ValueError("Specify a supported cohort and metric without exclusions or population adjustment.")
            if not window and UNRESOLVED_DATE.search(clause):
                raise ValueError("Which receipt-date range should I use?")
            bounds = window or ((START, END) if re.search(r"\b(?:overall|entire snapshot|across the snapshot)\b", clause, re.I) else inherited) or (START, END)
            if not START <= bounds[0] < bounds[1] <= END:
                outside = True
                unresolved.append("The requested dates fall outside the local snapshot.")
                continue
            inherited = inherited or window
            scope = Scope(start_date=bounds[0], end_date=bounds[1], **_filters(clause))
            name, denominator, options = selected
            metrics.append(MetricIntent(name, scope, denominator, periods, **options))
        except (ValueError, OverflowError) as error:
            unresolved.append(str(error))
    return QueryIntent(tuple(metrics), knowledge, tuple(dict.fromkeys(unresolved)), outside)
