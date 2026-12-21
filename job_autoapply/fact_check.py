import re

from . import llm, models, tailor

NUMBER_PATTERN = re.compile(r'\d[\d.,/]*[kKmMbB]?\+?%?\+?')
EMAIL_PATTERN = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
URL_PATTERN = re.compile(r'https?://[^\s)\]>]+')
TRAILING_PUNCTUATION = '.,/'
HEADING_PREFIX = '### '
FAILURE_REASON_ITEMS = 3

PROMPT_TEMPLATE = """\
You check a tailored CV and a cover letter against the facts the candidate gave.

List each claim in the tailored CV or the cover letter that the source CV and the saved answers do not support.
Rephrasing and dropping facts are fine. New facts are not: companies, roles, dates, numbers, skills, tools, degrees, achievements.
Use an empty list if every claim is supported.

Source CV:
{source_cv}

Saved answers:
{answers_text}

Tailored CV:
{cv_markdown}

Cover letter:
{cover_letter}
"""

CLAIMS_SCHEMA = {
    'type': 'object',
    'properties': {'unsupported_claims': {'type': 'array', 'items': {'type': 'string'}}},
    'required': ['unsupported_claims'],
    'additionalProperties': False,
}


THOUSANDS_PATTERN = re.compile(r'\d{1,3}(?:,\d{3})+|\d{1,3}(?:\.\d{3})+')
NUMBER_SUFFIXES = {'k': 1_000, 'm': 1_000_000, 'b': 1_000_000_000}
PHONE_NATIONAL_NUMBER_MIN_DIGITS = 7


def normalize_token(token: str) -> str:
    """Write a number one way, so 150k+, 150k, 150,000 and 150.000 count as the same fact."""
    core = token.lower().rstrip('+')
    if THOUSANDS_PATTERN.fullmatch(core):
        return core.replace(',', '').replace('.', '')
    if core[-1:] in NUMBER_SUFFIXES and core[:-1].replace('.', '', 1).isdigit():
        return str(round(float(core[:-1]) * NUMBER_SUFFIXES[core[-1]]))
    return core


SCALE_WORD_PATTERN = re.compile(r'(\d+(?:\.\d+)?)\s+(thousand|million|billion)\b', re.IGNORECASE)
SCALE_WORD_SUFFIXES = {'thousand': 'k', 'million': 'm', 'billion': 'b'}


def _write_scale_words_as_suffixes(text: str) -> str:
    """Turn "5 million" into "5m", so it matches "5M+" in the CV."""
    return SCALE_WORD_PATTERN.sub(lambda match: match[1] + SCALE_WORD_SUFFIXES[match[2].lower()], text)


def _tokens(text: str) -> list[str]:
    text = _write_scale_words_as_suffixes(text=text)
    numbers = [token.rstrip(TRAILING_PUNCTUATION) for token in NUMBER_PATTERN.findall(text)]
    urls = [url.rstrip('.,;:') for url in URL_PATTERN.findall(text)]
    return [*numbers, *EMAIL_PATTERN.findall(text), *urls]


def _headings(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.startswith(HEADING_PREFIX)]


def _is_known(token: str, known_tokens: set[str]) -> bool:
    """Tell whether the source has the token; a long number may also be a saved phone number without its country code."""
    normalized = normalize_token(token=token)
    if normalized in known_tokens:
        return True
    if not normalized.isdigit() or len(normalized) < PHONE_NATIONAL_NUMBER_MIN_DIGITS:
        return False
    return any(known.endswith(normalized) for known in known_tokens)


def find_new_tokens(source: str, generated: str) -> list[str]:
    """Return numbers, e-mails, URLs and `###` headings of the generated text that the source does not have."""
    known_tokens = {normalize_token(token=token) for token in _tokens(text=source)}
    known_headings = set(_headings(text=source))
    new_tokens = [token for token in _tokens(text=generated) if not _is_known(token=token, known_tokens=known_tokens)]
    new_headings = [heading for heading in _headings(text=generated) if heading not in known_headings]
    return list(dict.fromkeys([*new_tokens, *new_headings]))


def find_unsupported_claims(
    source_cv: str, answers_text: str, tailored: tailor.Tailored, llm: llm.Llm
) -> list[str]:
    """Ask the LLM which claims of the tailored texts the source does not support."""
    prompt = PROMPT_TEMPLATE.format(
        source_cv=source_cv,
        answers_text=answers_text,
        cv_markdown=tailored.cv_markdown,
        cover_letter=tailored.cover_letter,
    )
    return llm.ask_json(prompt=prompt, schema=CLAIMS_SCHEMA)['unsupported_claims']


def job_facts(job: models.Job) -> str:
    """Name the job's company, title and location, which a letter may repeat, such as N26 or Check24."""
    return f'{job.company}\n{job.title}\n{job.location}'


def find_problems(
    source_cv: str, answers_text: str, tailored: tailor.Tailored, job: models.Job, llm: llm.Llm
) -> list[str]:
    """Run both checks; the LLM check runs only if the cheap one passes. An empty list means the texts pass."""
    # The saved answers hold the project details too, so the CV may take their numbers
    problems = find_new_tokens(source=f'{source_cv}\n{answers_text}', generated=tailored.cv_markdown)
    letter_source = f'{source_cv}\n{answers_text}\n{job_facts(job=job)}'
    problems += find_new_tokens(source=letter_source, generated=tailored.cover_letter)
    if problems:
        return problems
    return find_unsupported_claims(source_cv=source_cv, answers_text=answers_text, tailored=tailored, llm=llm)


def failure_reason(problems: list[str]) -> str:
    """Build the manual-queue reason from the first problems."""
    return f"fact check failed: {'; '.join(problems[:FAILURE_REASON_ITEMS])}"
