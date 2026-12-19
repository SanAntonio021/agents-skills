"""Conservative identity rules shared by requests, reads and persisted readback."""
import re
import unicodedata


def normalize_doi(value):
    value = str(value or '').strip()
    value = re.sub(r'^doi:\s*', '', value, flags=re.I)
    value = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', value, flags=re.I)
    return value.strip().lower()


def normalize_text(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value or '')).split()).lower()


def year(value):
    match = re.search(r'\b[12][0-9]{3}\b', str(value or ''))
    return match.group(0) if match else normalize_text(value)


def creators(value):
    return [(x.get('creatorType', 'author'), normalize_text(x.get('name') or
        ((x.get('firstName') or '') + ' ' + (x.get('lastName') or '')))) for x in value or []]


def duplicate_identity(left, right):
    """Two stored parents only. Never fall back from a one-sided or invalid DOI."""
    raw = [data.get('DOI', '') for data in (left, right)]
    if not all(isinstance(value, str) for value in raw):
        return None
    if any(value.strip() for value in raw):
        a, b = map(normalize_doi, raw)
        return 'doi' if a == b and re.fullmatch(r'10\.\d{4,9}/\S+', a) else None

    def signature(data):
        if not isinstance(data.get('title'), str) or not isinstance(data.get('date'), str):
            return None
        title = normalize_text(data['title'])
        years = re.findall(r'(?<!\d)[12][0-9]{3}(?!\d)', data['date'])
        people = data.get('creators')
        if not title or len(years) != 1 or not isinstance(people, list):
            return None
        authors = []
        for person in people:
            if not isinstance(person, dict) or not person.get('creatorType'):
                return None
            if person['creatorType'] == 'author':
                if (not all(isinstance(person.get(k, ''), str) for k in ('name', 'firstName', 'lastName'))
                        or not normalize_text(person.get('name') or person.get('lastName'))):
                    return None
                authors.append(person)
        return (title, creators(authors), years[0]) if authors else None

    first = signature(left)
    return 'title_authors_year' if first and first == signature(right) else None


def match_identity(data, identity):
    if data.get('itemType') in {'attachment', 'note', 'annotation'} or data.get('deleted') or data.get('parentItem'):
        return 'parent_not_regular'
    if normalize_text(data.get('title')) != normalize_text(identity['title']):
        return 'title_conflict'
    wanted, stored = normalize_doi(identity.get('doi')), normalize_doi(data.get('DOI'))
    if wanted and stored and wanted != stored:
        return 'doi_conflict'
    if identity.get('date') and year(data.get('date')) != year(identity['date']):
        return 'date_conflict' if data.get('date') else 'identity_evidence_insufficient'
    if identity.get('creators') and creators(data.get('creators')) != creators(identity['creators']):
        return 'creators_conflict' if data.get('creators') else 'identity_evidence_insufficient'
    if wanted and stored:
        return None
    same_url = bool(identity.get('url') and str(data.get('url', '')).strip() == identity['url'].strip())
    same_people_year = bool(identity.get('creators') and identity.get('date')
        and creators(data.get('creators')) == creators(identity['creators'])
        and year(data.get('date')) == year(identity['date']))
    return None if same_url or same_people_year else 'identity_evidence_insufficient'


def related(data, identity):
    return (normalize_text(data.get('title')) == normalize_text(identity['title'])
        or bool(identity.get('doi') and normalize_doi(data.get('DOI')) == normalize_doi(identity['doi']))
        or bool(identity.get('creators') and identity.get('date')
            and creators(data.get('creators')) == creators(identity['creators'])
            and year(data.get('date')) == year(identity['date'])))
