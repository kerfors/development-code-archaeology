"""Builds code_inventory/notebooks/code_inventory.ipynb.

Inventory of the development codes of one company prefix (first run: AZD) that have surfaced in two public sources:
PubChem (code as a compound synonym, so a structure is public) and AACT (code in a ClinicalTrials.gov record). One row
per code key, with what each source holds for it, plus one row per trial and code. Started 2026-12-02 from Chris
Southan's questions: what share of the AZ portfolio do the 343 PubChem compounds represent, how many AZD codes with a
structure have surfaced, and can the ClinicalTrials.gov "AZD" hits be cleaned up.

Steps 2-4 (synonyms, codes, title/InChIKey/parent) are copied unchanged from
pubchem_codes/notebooks/pubchem_code_synonyms.ipynb; its Wikidata steps are left out. Step 1 uses a wildcard query
as seed, because the original token query misses compounds (ticagrelor); the original is run for comparison.
New: 4b. PubChem substances and GtoPdb antibodies, 5. AACT search by prefix, 6. codes in the AACT values, 6b. PubChem name lookup for every code key, 6c. ChEMBL molecule type for every code key,
7. inventory (with pubchem_structure, modality_flag, other_lead_sponsors), 8. summary, ReadMe and export.
Code grammar (PREFIX, DIGITS, USUAL_DIGITS, COMPANY_SPONSORS) is set in the settings cell.

Change this builder, not the notebook. Run: python code_inventory/tools/build_code_inventory_notebook.py
"""
import json
import os

NOTEBOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "notebooks", "code_inventory.ipynb")


def markdown_cell(text):
    lines = text.strip("\n").split("\n")
    return {"cell_type": "markdown", "metadata": {}, "source": [l + "\n" for l in lines[:-1]] + [lines[-1]]}


def code_cell(text):
    lines = text.strip("\n").split("\n")
    return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [],
            "source": [l + "\n" for l in lines[:-1]] + [lines[-1]]}


cells = []

cells.append(markdown_cell(r'''
# Development code inventory: PubChem and AACT

### Why this notebook exists

Chris Southan (2026-12-01), on the 343 PubChem compounds with an AZD synonym: roughly what proportion of the AZ
development portfolio do they represent, how many AZD codes with a structure have ever surfaced in the public domain,
and can the ClinicalTrials.gov hits for "AZD" be cleaned up? This notebook lists, for one company prefix, **every code
key found in PubChem synonyms or in AACT**, and what each source holds for it.

- In PubChem: the code is a synonym of a compound, so a structure is public (code → structure).
- In AACT: the code is in a ClinicalTrials.gov record (code → trials).
- Only in AACT: the code reached the clinic, but no public structure carries it as a synonym.

The union is "codes surfaced in these two sources". It is not the company's portfolio; other sources (company
pipeline pages, ChEMBL, literature, Southan's 2014 NCATS/AZ-MRC set on Figshare) can be added later as columns.

### Steps

1. PubChem compound search (E-utilities `esearch`, database `pccompound`): the prefix with a wildcard as seed;
   Chris Southan's original token query run for comparison.
2. Synonyms per CID (PUG REST).
3. Codes extracted from the synonyms, kept exactly as printed; a key without separators only for grouping.
4. Title, InChIKey and parent CID per compound (salts point to their parent).
   4b. PubChem substances: the same query on `pcsubstance`, plus GtoPdb's curated antibodies; finds codes on
   substances without structure (biologics) and on substances whose compound does not carry the code.
5. AACT: every value with the prefix followed by digits, in `interventions.name`, `intervention_other_names.name`,
   `studies.brief_title`, `studies.official_title` and `id_information.id_value`; with study phase, status, start
   date and lead sponsor.
6. Codes extracted from the AACT values with the same expression as in step 3.
   6b. PubChem name lookup for every code key, for compounds the search misses.
   6c. ChEMBL molecule type for every code key (modality: small molecule, antibody, oligonucleotide, ...).
7. Inventory, one row per code key: PubChem CIDs and parents, AACT trials, fields, dates, sponsors, flags.
8. Summary figures, ReadMe sheet, export to Excel (with layout) and CSV.

Steps 2–4 are copied unchanged from `pubchem_codes/notebooks/pubchem_code_synonyms.ipynb` (without its Wikidata
steps). Step 1 differs: the original query misses compounds (see section 1), so the seed is a wildcard search.

### Rules

- A PubChem synonym or a trial record is a name given by a depositor or sponsor, not evidence of who conferred the
  code.
- Codes are kept as printed; the code key (separators removed, upper case) is only for grouping and comparison.
- Codes with an unusual number length are kept and flagged, not dropped. One trailing letter is part of the code
  (AZD0530d); a longer letter run straight after the digits is left out of the code and shown in the flag as
  "followed by ...", for review.
- AACT is searched by the prefix pattern, not by a list of known codes, so codes that only AACT has are found.
  Study codes that do not contain the development code (AstraZeneca D-codes such as D3562C00096) are not searched
  (rule 3 in `patterns/README.md`).
- Every PubChem, E-utilities and ChEMBL request is cached in `code_inventory/output/cache/` (one JSON per request). Delete a file
  to refresh it.
  AACT is queried live; its last update date is recorded in the run sheet.

### Outputs (git-ignored, `code_inventory/output/`)

`code_inventory_<PREFIX>.xlsx` with sheets ReadMe, summary, inventory, trials, compounds, codes, substances,
pubchem_lookup, chembl, aact_no_code, run;
the same tables as CSV.
'''))

cells.append(markdown_cell("## 0. Settings"))

cells.append(code_cell(r'''
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import psycopg2
from dotenv import dotenv_values

# Code grammar: change these for another company prefix (GSK, ...)
PREFIX = "AZD"
DIGITS = (3, 6)  # digits accepted after the prefix (min, max)
USUAL_DIGITS = 4  # AZD codes are AZD + 4 digits; other lengths are flagged for review
COMPANY_SPONSORS = ["AstraZeneca"]  # lead sponsor names counted as the company itself; any other is flagged in
# other_lead_sponsors (subsidiaries such as MedImmune or Alexion count as other until added here)
QUERY = f'({PREFIX}*[Synonym]) NOT impurity'  # wildcard: finds compounds the token query misses (e.g. ticagrelor)
QUERY_TOKEN = f'("{PREFIX}"[Synonym]) NOT impurity'  # Chris Southan's original query, run for comparison
CODE_RE = re.compile(rf"(?<![A-Z0-9]){PREFIX}[- ]?(\d{{{DIGITS[0]},{DIGITS[1]}}})([A-Z]*)(?![0-9])", re.IGNORECASE)
# One trailing letter is part of the code (AZD0530d). A longer letter run (AZD-1152HQPA, AZD0530difumarate) is not
# taken into the code; it is recorded in the flag as "followed by ..." for review.
# AACT prefilter (PostgreSQL, case-insensitive); codes are then taken from the values with CODE_RE
AACT_RE = rf"(^|[^a-z0-9]){PREFIX.lower()}[- ]?[0-9]{{{DIGITS[0]},{DIGITS[1]}}}"

REPO_ROOT = Path.cwd().resolve()
while not (REPO_ROOT / ".git").exists():
    assert REPO_ROOT != REPO_ROOT.parent, "run the notebook inside the repository"
    REPO_ROOT = REPO_ROOT.parent
OUT_DIR = REPO_ROOT / "code_inventory/output"
CACHE_DIR = OUT_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
PUG = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
USER_AGENT = "development-code-archaeology/code-inventory (https://github.com/kerfors/development-code-archaeology)"
PAUSE = 0.35  # seconds between uncached requests (NCBI and PubChem fair use)
RETRY_CODES = {429, 500, 502, 503, 504}  # 500: ChEMBL answers it under load
RETRY_PAUSES = [5, 15, 30, 60, 120]  # ChEMBL answered 500 for about 2 of 3 requests on 3 December 2026
BATCH = 100  # CIDs per PUG REST POST
ESUMMARY_BATCH = 400  # SIDs per E-utilities esummary POST
GTOPDB_ANTIBODY_QUERY = 'gtopdb_antibody[comment] AND "IUPHAR/BPS Guide to PHARMACOLOGY"[SourceName]'
NON_SMALL_MOLECULE = {"Antibody", "Antibody drug conjugate", "Protein", "Oligonucleotide", "Oligosaccharide", "Enzyme",
                      "Cell", "Gene"}  # ChEMBL molecule types that a PubChem compound structure cannot represent whole
USE_CHEMBL = True  # False: skip step 6c (ChEMBL unavailable); ChEMBL columns stay empty, ReadMe and summary say so
IDSM_SPARQL = "https://idsm.elixir-czech.cz/sparql/endpoint/idsm"  # IDSM: ChEMBL (and PubChem) RDF, ELIXIR Czech
IDSM_BATCH = 400  # code spellings per SPARQL query

# AACT credentials from REPO_ROOT/.env (git-ignored, keys as in .env.example); values are never printed
ENV_FILE = REPO_ROOT / ".env"
assert ENV_FILE.is_file(), f"{ENV_FILE} not found: copy .env.example to .env and fill in the AACT keys"
env = dotenv_values(ENV_FILE)
missing = [k for k in ["AACT_USER", "AACT_PASSWORD"] if not env.get(k)]
assert not missing, f"{ENV_FILE} has no value for: {missing}"
AACT_HOST = "aact-db.ctti-clinicaltrials.org"
AACT_PORT = 5432
AACT_DATABASE = "aact"
AACT_SCHEMA = "ctgov"

RUN_STARTED = datetime.now(timezone.utc).isoformat(timespec="seconds")
print(f"prefix {PREFIX}; query {QUERY}; comparison query {QUERY_TOKEN}; AACT pattern {AACT_RE}; cache {CACHE_DIR}")
'''))

cells.append(code_cell(r'''
def _cache_file(key):
    return CACHE_DIR / (hashlib.sha1(key.encode()).hexdigest() + ".json")


def fetch_json(url, post=None, accept="application/json", cache_key=None):
    """GET (or POST form data) and parse JSON. Cached by URL + body. None for HTTP 404."""
    key = cache_key or (url + "|" + (post or ""))
    f = _cache_file(key)
    if f.exists():
        return json.loads(f.read_text())["data"]
    data = post.encode() if post is not None else None
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    if post is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    for attempt, wait in enumerate([PAUSE] + RETRY_PAUSES):
        time.sleep(wait)
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                body = json.load(r)
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                body = None
                break
            if e.code in RETRY_CODES and attempt < len(RETRY_PAUSES):
                print(f"HTTP {e.code} on {url[:80]} — retry {attempt + 1} of {len(RETRY_PAUSES)} in {RETRY_PAUSES[attempt]} s")
                continue
            raise
    f.write_text(json.dumps({"key": key, "retrieved": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "data": body}))
    return body


def chunks(seq, n):
    seq = list(seq)
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def code_key(code):
    return re.sub(r"[^A-Z0-9]", "", code.upper())
'''))

cells.append(markdown_cell(r'''
## 1. PubChem compound search

Two searches through E-utilities. `QUERY` (prefix with wildcard) is the seed for the rest of the notebook.
`QUERY_TOKEN` is Chris Southan's original query; it misses compounds whose AZD synonyms the search does not match
as the token "AZD" (ticagrelor, CID 9871419, has "AZD6140", "AZD-6140" and "AZD 6140" but is not in its result).
Fail fast if a count differs from the CIDs returned, if Entrez warns about the query (for example a truncated
wildcard expansion), or if the seed does not contain every CID of the original query.
'''))

cells.append(code_cell(r'''
def esearch(term, db="pccompound"):
    params = urllib.parse.urlencode({"db": db, "term": term, "retmax": 100000, "retmode": "json"})
    es = fetch_json(f"{EUTILS}/esearch.fcgi?{params}")["esearchresult"]
    assert not es.get("warninglist"), f"Entrez warnings for {term}: {es['warninglist']}"
    found = sorted(int(c) for c in es["idlist"])
    assert int(es["count"]) == len(found), f"esearch count {es['count']} but {len(found)} CIDs returned for {term}"
    return found


cids = esearch(QUERY)
token_cids = esearch(QUERY_TOKEN)
not_in_seed = sorted(set(token_cids) - set(cids))
assert not not_in_seed, f"CIDs of the original query missing from the seed: {not_in_seed}"
print(f"seed {QUERY}: {len(cids)} compounds; original {QUERY_TOKEN}: {len(token_cids)} compounds")
'''))

cells.append(markdown_cell(r'''
## 2. Synonyms per CID
'''))

cells.append(code_cell(r'''
syn_rows = []
for batch in chunks(cids, BATCH):
    res = fetch_json(f"{PUG}/compound/cid/synonyms/JSON", post="cid=" + ",".join(map(str, batch)))
    assert res is not None, f"no synonyms for batch starting {batch[0]}"
    for info in res["InformationList"]["Information"]:
        for i, s in enumerate(info.get("Synonym", [])):
            syn_rows.append({"cid": info["CID"], "rank": i + 1, "synonym": s})
synonyms = pd.DataFrame(syn_rows, columns=["cid", "rank", "synonym"])
missing = sorted(set(cids) - set(synonyms.cid))
print(f"{len(synonyms)} synonyms for {synonyms.cid.nunique()} CIDs; CIDs without synonyms: {missing}")
'''))

cells.append(markdown_cell(r'''
## 3. Codes in the synonyms

Every match of the prefix followed by digits (and an optional letter) is a code as printed. The rest of the
synonym (for example "sodium", "TOSYLATE") is kept as `synonym`. CIDs where the search matched but no code is found
are listed: they show what the `[Synonym]` field matched instead.
'''))

cells.append(code_cell(r'''
code_rows = []
for r in synonyms.itertuples():
    for m in CODE_RE.finditer(r.synonym):
        letters = m.group(2)
        printed = m.group(0) if len(letters) <= 1 else m.group(0)[:-len(letters)]
        flags = ([f"{len(m.group(1))} digits"] if len(m.group(1)) != USUAL_DIGITS else []) + \
                ([f"followed by {letters}"] if len(letters) > 1 else [])
        code_rows.append({"cid": r.cid, "synonym_rank": r.rank, "synonym": r.synonym, "code_as_printed": printed,
                          "code_key": code_key(printed), "digits": len(m.group(1)), "flag": "; ".join(flags)})
codes = pd.DataFrame(code_rows, columns=["cid", "synonym_rank", "synonym", "code_as_printed", "code_key", "digits",
                                         "flag"])
no_code = sorted(set(cids) - set(codes.cid))
print(f"{len(codes)} code mentions, {codes.code_key.nunique()} distinct code keys, on {codes.cid.nunique()} CIDs")
print(f"flagged: {sorted(codes.loc[codes.flag != '', 'code_key'].unique())}")
print(f"CIDs matched by the search but without a code in their synonyms: {len(no_code)}")
synonyms[synonyms.cid.isin(no_code) & synonyms.synonym.str.contains(PREFIX, case=False)].head(20)
'''))

cells.append(markdown_cell(r'''
## 4. Title, InChIKey and parent

A salt record (e.g. "AZD7259 TOSYLATE") points to its parent compound; Wikidata items usually sit on the parent.
'''))

cells.append(code_cell(r'''
def properties(cid_list):
    rows = []
    for batch in chunks(cid_list, BATCH):
        res = fetch_json(f"{PUG}/compound/cid/property/Title,InChIKey,MolecularFormula/JSON",
                         post="cid=" + ",".join(map(str, batch)))
        rows += res["PropertyTable"]["Properties"]
    return pd.DataFrame(rows).rename(columns={"CID": "cid", "Title": "title", "InChIKey": "inchikey",
                                              "MolecularFormula": "formula"})


parent_rows = []
for c in cids:
    # per CID: a POST with several CIDs returns one flat parent list without the mapping back to the input
    res = fetch_json(f"{PUG}/compound/cid/{c}/cids/JSON?cids_type=parent")
    # 404 = PubChem gives no parent (seen for a salt record: CID 9950225 lesogaberan napadisylate); kept empty
    parent_rows.append({"cid": c, "parent_cid": "; ".join(map(str, res["IdentifierList"]["CID"])) if res else ""})
parents = pd.DataFrame(parent_rows, columns=["cid", "parent_cid"]).drop_duplicates("cid")
compounds = properties(cids).merge(parents, on="cid", how="left")
compounds["is_own_parent"] = compounds.cid.astype(str) == compounds.parent_cid
no_parent = sorted(compounds.loc[compounds.parent_cid == "", "cid"])
print(f"no parent in PubChem: {len(no_parent)} {no_parent}")
parent_cids = sorted({int(p) for v in compounds.parent_cid.dropna() for p in str(v).split("; ") if p} - set(cids))
parent_props = properties(parent_cids) if parent_cids else pd.DataFrame(columns=["cid", "title", "inchikey", "formula"])
print(f"{len(compounds)} compounds; {int((~compounds.is_own_parent & (compounds.parent_cid != '')).sum())} point to another parent; "
      f"{len(parent_cids)} parents outside the search result")
compounds.head()
'''))

cells.append(markdown_cell(r'''
## 4b. PubChem substances

The compound search (step 1) sees only codes on compound records. Substances (SIDs) are what depositors submit;
biologics are often deposited without a structure, so they have no compound (CID) at all, and a code can sit on a
substance's synonyms but not on its compound's. The same query is run on `pcsubstance`; E-utilities `esummary`
gives each substance's synonyms, source, comments and the CIDs it links to.

Guide to Pharmacology (GtoPdb) marks its curated antibodies with the comment `gtopdb_antibody` (tip from Chris
Southan). Its whole antibody set is read too, and scanned for codes, so a code there is found even when the
synonym search does not match it.

Per code: `substance_cids` empty = deposited, but no structure (`pubchem_structure` = "no: substance only" in step 7).
'''))

cells.append(code_cell(r'''
def esummary_substances(sids):
    out = {}
    for batch in chunks(sids, ESUMMARY_BATCH):
        res = fetch_json(f"{EUTILS}/esummary.fcgi", post=urllib.parse.urlencode(
            {"db": "pcsubstance", "id": ",".join(map(str, batch)), "retmode": "json"}))["result"]
        missing_sids = set(map(str, batch)) - set(res["uids"])
        assert not missing_sids, f"esummary returned no summary for SIDs {sorted(missing_sids)[:10]}"
        for u in res["uids"]:
            out[int(u)] = res[u]
    return out


def codes_in(text):
    """(code as printed, code key, flag) for every code in a text; same rules as step 3."""
    found = []
    for m in CODE_RE.finditer(text or ""):
        letters = m.group(2)
        printed = m.group(0) if len(letters) <= 1 else m.group(0)[:-len(letters)]
        flags = ([f"{len(m.group(1))} digits"] if len(m.group(1)) != USUAL_DIGITS else []) + \
                ([f"followed by {letters}"] if len(letters) > 1 else [])
        found.append((printed, code_key(printed), "; ".join(flags)))
    return found


substance_sids = esearch(QUERY, db="pcsubstance")
gtopdb_antibody_sids = set(esearch(GTOPDB_ANTIBODY_QUERY, db="pcsubstance"))
summaries = esummary_substances(sorted(set(substance_sids) | gtopdb_antibody_sids))
sub_rows = []
for sid, s in summaries.items():
    for syn in s["synonymlist"]:
        for printed, key, flag in codes_in(syn):
            sub_rows.append({"code_key": key, "code_as_printed": printed, "sid": sid, "source": s["currentsourcename"],
                             "cids": "; ".join(s["compoundidlist"]), "gtopdb_antibody": sid in gtopdb_antibody_sids,
                             "flag": flag})
sub_codes = pd.DataFrame(sub_rows, columns=["code_key", "code_as_printed", "sid", "source", "cids", "gtopdb_antibody",
                                            "flag"]).drop_duplicates()
per_key = sub_codes.groupby("code_key").cids.agg(lambda s: any(v for v in s))
print(f"substance search: {len(substance_sids)} SIDs; GtoPdb antibodies: {len(gtopdb_antibody_sids)} SIDs")
print(f"code keys on substances: {sub_codes.code_key.nunique()}; without any linked CID: {int((~per_key).sum())}; "
      f"not on compound records (step 3): {len(set(sub_codes.code_key) - set(codes.code_key))}")
print(f"GtoPdb antibodies carrying a code: {sorted(sub_codes.loc[sub_codes.gtopdb_antibody, 'code_key'].unique())}")
'''))

cells.append(markdown_cell(r'''
## 5. AACT search by prefix

Every value that matches the prefix followed by digits, in five fields, with the field it came from. For a match in
an intervention name or other name, the intervention's `intervention_type` (Drug, Biological, Genetic, ...) is kept;
other names reach it through `intervention_other_names.intervention_id`. Titles and id_information have no
intervention, so no type. Study details (phase, status, start date, lead sponsor) are added per trial.
'''))

cells.append(code_cell(r'''
def run_query(query, params=None):
    conn = psycopg2.connect(host=AACT_HOST, port=AACT_PORT, database=AACT_DATABASE, user=env["AACT_USER"],
                            password=env["AACT_PASSWORD"], options=f"-c search_path={AACT_SCHEMA}")
    try:
        return pd.read_sql_query(query, conn, params=params)
    finally:
        conn.close()


AACT_LAST_UPDATE = str(run_query("SELECT MAX(updated_at) AS u FROM studies").u.iloc[0])
print(f"AACT last update (studies.updated_at): {AACT_LAST_UPDATE}")

AACT_FIELDS = [
    ("interventions.name",
     "SELECT nct_id, name AS value, intervention_type FROM interventions WHERE name ~* %s"),
    ("intervention_other_names.name",
     """SELECT o.nct_id, o.name AS value, i.intervention_type FROM intervention_other_names o
        JOIN interventions i ON i.id = o.intervention_id WHERE o.name ~* %s"""),
    ("studies.brief_title",
     "SELECT nct_id, brief_title AS value, NULL AS intervention_type FROM studies WHERE brief_title ~* %s"),
    ("studies.official_title",
     "SELECT nct_id, official_title AS value, NULL AS intervention_type FROM studies WHERE official_title ~* %s"),
    ("id_information.id_value",
     "SELECT nct_id, id_value AS value, NULL AS intervention_type FROM id_information WHERE id_value ~* %s"),
]
hits = pd.concat([run_query(sql, (AACT_RE,)).assign(field=label) for label, sql in AACT_FIELDS], ignore_index=True)
hits = hits.drop_duplicates(["nct_id", "field", "value", "intervention_type"])
print(hits.groupby("field").agg(values=("value", "size"), trials=("nct_id", "nunique")))
print(f"together: {hits.nct_id.nunique()} trials")

study_info = run_query("""SELECT s.nct_id, s.brief_title, s.phase, s.overall_status, s.start_date, sp.name AS lead_sponsor
                          FROM studies s LEFT JOIN sponsors sp ON sp.nct_id = s.nct_id AND sp.lead_or_collaborator = 'lead'
                          WHERE s.nct_id = ANY(%s)""", (sorted(hits.nct_id.unique()),))
assert study_info.nct_id.nunique() == hits.nct_id.nunique(), "study details missing for some trials"
study_info = study_info.groupby("nct_id").agg(
    brief_title=("brief_title", "first"), phase=("phase", "first"), overall_status=("overall_status", "first"),
    start_date=("start_date", "first"), lead_sponsor=("lead_sponsor", lambda s: "; ".join(sorted(set(s.dropna()))))
).reset_index()
'''))

cells.append(markdown_cell(r'''
## 6. Codes in the AACT values

Same expression and flags as in step 3. A value can hold several codes (combination trials, titles). Values where
the prefilter matched but no code is taken are listed: they show what the SQL pattern matched instead.
'''))

cells.append(code_cell(r'''
aact_rows = []
for r in hits.itertuples():
    for m in CODE_RE.finditer(r.value):
        letters = m.group(2)
        printed = m.group(0) if len(letters) <= 1 else m.group(0)[:-len(letters)]
        flags = ([f"{len(m.group(1))} digits"] if len(m.group(1)) != USUAL_DIGITS else []) + \
                ([f"followed by {letters}"] if len(letters) > 1 else [])
        aact_rows.append({"nct_id": r.nct_id, "field": r.field, "value": r.value,
                          "intervention_type": r.intervention_type, "code_as_printed": printed,
                          "code_key": code_key(printed), "digits": len(m.group(1)), "flag": "; ".join(flags)})
aact_codes = pd.DataFrame(aact_rows, columns=["nct_id", "field", "value", "intervention_type", "code_as_printed",
                                              "code_key", "digits", "flag"])
trials = aact_codes.merge(study_info, on="nct_id", how="left")
no_code_values = hits.merge(aact_codes[["nct_id", "field", "value"]].drop_duplicates(), how="left", indicator=True)
no_code_values = no_code_values[no_code_values._merge == "left_only"].drop(columns="_merge")
print(f"{len(aact_codes)} code mentions, {aact_codes.code_key.nunique()} distinct code keys, "
      f"in {aact_codes.nct_id.nunique()} trials")
print(f"flagged: {sorted(aact_codes.loc[aact_codes.flag != '', 'code_key'].unique())}")
print(f"values matched by the SQL pattern but without a code: {len(no_code_values)}")
no_code_values.head(20)
'''))

cells.append(markdown_cell(r'''
## 6b. PubChem name lookup for every code key

Every code key from PubChem (steps 3 and 4b) or AACT (step 6) is looked up by name (PUG REST `compound/name/<name>/cids`),
as the key and with a hyphen after the prefix. The search in step 1 does not find every compound that carries a
code: for AZD6140 it gives ticagrelor-d4 and an unnamed record, while the name lookup gives ticagrelor (CID 9871419).
Only CIDs not already in the seed are kept (`added_by_lookup`). A hit counts only when one of the compound's synonyms
carries the code key (checked with `CODE_RE`); other hits are listed for review. Parent CIDs as in step 4.
'''))

cells.append(code_cell(r'''
lookup_keys = sorted(set(aact_codes.code_key) | set(codes.code_key) | set(sub_codes.code_key))
lookup_rows = []
for k in lookup_keys:
    rest = k[len(PREFIX):]
    for name in [k, f"{PREFIX}-{rest}"]:
        res = fetch_json(f"{PUG}/compound/name/{urllib.parse.quote(name)}/cids/JSON")
        for c in (res["IdentifierList"]["CID"] if res else []):
            lookup_rows.append({"code_key": k, "name_tried": name, "cid": c})
lookup_hits = pd.DataFrame(lookup_rows, columns=["code_key", "name_tried", "cid"])
lookup_hits = lookup_hits.groupby(["code_key", "cid"]).name_tried.agg("; ".join).reset_index()
lookup_hits = lookup_hits[~lookup_hits.cid.isin(cids)].reset_index(drop=True)  # added_by_lookup only

lookup_cids = sorted(set(lookup_hits.cid))
lookup_syn = {}
for batch in chunks(lookup_cids, BATCH):
    res = fetch_json(f"{PUG}/compound/cid/synonyms/JSON", post="cid=" + ",".join(map(str, batch)))
    for info in res["InformationList"]["Information"]:
        lookup_syn[info["CID"]] = info.get("Synonym", [])


def synonym_has_code(key, cid):
    for s in lookup_syn.get(cid, []):
        for m in CODE_RE.finditer(s):
            letters = m.group(2)
            printed = m.group(0) if len(letters) <= 1 else m.group(0)[:-len(letters)]
            if code_key(printed) == key:
                return True
    return False


lookup_hits["synonym_has_code"] = [synonym_has_code(k, c) for k, c in zip(lookup_hits.code_key, lookup_hits.cid)]
lookup_hits["synonym_has_code"] = lookup_hits.synonym_has_code.astype(bool)
lookup_parent_rows = []
for c in lookup_cids:
    res = fetch_json(f"{PUG}/compound/cid/{c}/cids/JSON?cids_type=parent")
    lookup_parent_rows.append({"cid": c, "parent_cid": "; ".join(map(str, res["IdentifierList"]["CID"])) if res else ""})
lookup = lookup_hits.merge(pd.DataFrame(lookup_parent_rows, columns=["cid", "parent_cid"]), on="cid", how="left")
if lookup_cids:
    lookup = lookup.merge(properties(lookup_cids)[["cid", "title", "inchikey"]], on="cid", how="left")
else:
    lookup = lookup.assign(title=None, inchikey=None)
print(f"{len(lookup_keys)} code keys looked up; {lookup.loc[lookup.synonym_has_code, 'cid'].nunique()} CIDs added by "
      f"lookup, for {lookup.loc[lookup.synonym_has_code, 'code_key'].nunique()} code keys; "
      f"hits without the code in their synonyms (review): {int((~lookup.synonym_has_code).sum())}")
lookup
'''))

cells.append(markdown_cell(r'''
## 6c. ChEMBL molecule type for every code key

AACT's `intervention_type` is the sponsor's label: antibodies, antibody-drug conjugates and oligonucleotides are
often registered as "Drug". ChEMBL's curated substance type (Small molecule, Antibody, Antibody drug conjugate,
Protein, Oligonucleotide, Unknown, ...) gives the modality where ChEMBL has the code.

ChEMBL is read through IDSM (Integrated Database of Small Molecules, ELIXIR Czech), a SPARQL endpoint over the
ChEMBL and PubChem RDF; the ChEMBL web service timed out for days in December 2026. One query per batch matches
each code key, in five spellings (`AZD6140`, `AZD-6140`, `AZD 6140`, `Azd6140`, `Azd-6140`), exactly against
ChEMBL's `skos:altLabel`, and returns the molecule, its preferred name, `chembl:substanceType` and
`chembl:highestDevelopmentPhase`. Only parent molecules carry the code as a label in IDSM; salt forms do not
appear. The ChEMBL release IDSM holds is read from its VoID description and recorded in the run sheet. A code key
without a hit is a result too: not in ChEMBL.

`USE_CHEMBL = False` (settings) skips this step. The ChEMBL columns then stay empty, and the ReadMe, the summary
and the run sheet say that ChEMBL was not used; "not in ChEMBL" must not be read from such a run.
'''))

cells.append(code_cell(r'''
def sparql(query):
    res = fetch_json(IDSM_SPARQL, post=urllib.parse.urlencode({"query": query}),
                     accept="application/sparql-results+json")
    return res["results"]["bindings"]


def label_spellings(key):
    rest = key[len(PREFIX):]
    title = PREFIX.capitalize()
    return [key, f"{PREFIX}-{rest}", f"{PREFIX} {rest}", f"{title}{rest}", f"{title}-{rest}"]


CHEMBL_RELEASE = ""
chembl_rows = []
if USE_CHEMBL:
    release = sparql("""PREFIX dcterms: <http://purl.org/dc/terms/> PREFIX pav: <http://purl.org/pav/>
        SELECT ?v WHERE { GRAPH <https://idsm.elixir-czech.cz/.well-known/void> {
        ?s dcterms:title "ChEMBL" ; pav:version ?v } }""")
    assert release, "IDSM VoID gives no ChEMBL version"
    CHEMBL_RELEASE = release[0]["v"]["value"]
    label_to_key = {s: k for k in lookup_keys for s in label_spellings(k)}
    labels = sorted(label_to_key)
    for batch in chunks(labels, IDSM_BATCH):
        values = " ".join(json.dumps(s) for s in batch)
        for b in sparql(f"""PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
            PREFIX cco: <http://rdf.ebi.ac.uk/terms/chembl#>
            SELECT ?lab ?m ?name ?type ?phase WHERE {{
              VALUES ?lab {{ {values} }}
              ?m skos:altLabel ?lab ; cco:substanceType ?type .
              OPTIONAL {{ ?m skos:prefLabel ?name }}
              OPTIONAL {{ ?m cco:highestDevelopmentPhase ?phase }} }}"""):
            chembl_rows.append({"code_key": label_to_key[b["lab"]["value"]],
                                "chembl_id": b["m"]["value"].rsplit("/", 1)[1],
                                "pref_name": b.get("name", {}).get("value"),
                                "molecule_type": b["type"]["value"],
                                "max_phase": b.get("phase", {}).get("value")})
else:
    print("USE_CHEMBL = False: step 6c skipped, ChEMBL columns stay empty")
chembl = pd.DataFrame(chembl_rows, columns=["code_key", "chembl_id", "pref_name", "molecule_type",
                                            "max_phase"]).drop_duplicates()
if USE_CHEMBL:
    print(f"ChEMBL release {CHEMBL_RELEASE} (via IDSM); {len(lookup_keys)} code keys searched; "
          f"found: {chembl.code_key.nunique()} code keys, {chembl.chembl_id.nunique()} molecules")
    print(chembl.drop_duplicates("code_key").molecule_type.value_counts(dropna=False))
chembl.head()
'''))

cells.append(markdown_cell(r'''
## 7. Inventory

One row per code key from either source.

- `source`: `both` (PubChem and AACT), `pubchem_only` or `aact_only`. PubChem here means the compound search (step 1),
  the substances (4b) or the name lookup (6b).
- `pubchem_via`: any of `search`, `substance`, `lookup`.
- `pubchem_structure`: `yes` (a CID carries the code, through a compound, a substance or the lookup), `no: substance
  only` (deposited as substance without structure) or `not in PubChem`.
- Substance columns (4b): number of SIDs, their sources, the CIDs they link to; `gtopdb_antibody` = a GtoPdb antibody
  substance carries the code.
- `other_lead_sponsors`: lead sponsors of the code's trials that are not in `COMPANY_SPONSORS` (licensing,
  partnering, investigator-sponsored trials).
- `modality_flag`: PubChem has a structure for the code, but ChEMBL or GtoPdb says it is not a small molecule (for
  example an antibody-drug conjugate whose payload carries the code). The structure is then a part of the product,
  not the product.
- `in_token_query`: the code is on a compound that Chris Southan's original query also returns.
- PubChem columns: the CIDs whose synonyms carry the code, their parent CIDs, titles and the code as printed there.
- Lookup columns: CIDs added by 6b (not in the seed) and their parents, only hits whose synonyms carry the code.
- AACT columns: number of trials, fields the code was found in, first and last start date, phases, lead sponsors
  and the code as printed there. `aact_trials_title_only` counts trials where the code is only in a title, not in
  an intervention, other name or id_information. `aact_intervention_types`: the intervention types of the
  interventions whose name or other name carries the code (empty when the code is only in titles or id_information).
- ChEMBL columns (6c): molecules whose synonyms carry the code, their preferred names, molecule types and the highest
  max_phase. Empty: not in ChEMBL.
- `flag`: the flags from both sources.
'''))

cells.append(code_cell(r'''
def joined(s):
    return "; ".join(sorted({str(v) for v in s.dropna() if str(v) != ""}))


pc = codes.merge(compounds[["cid", "title", "parent_cid"]], on="cid", how="left").groupby("code_key").agg(
    pubchem_cids=("cid", joined), pubchem_parent_cids=("parent_cid", joined), pubchem_titles=("title", joined),
    pubchem_as_printed=("code_as_printed", joined), pubchem_flag=("flag", joined)).reset_index()
pc["pubchem_compounds"] = pc.pubchem_cids.str.split("; ").str.len()
pc["pubchem_parents"] = pc.pubchem_parent_cids.apply(lambda v: len(v.split("; ")) if v else 0)
pc["in_token_query"] = pc.code_key.isin(codes.loc[codes.cid.isin(token_cids), "code_key"])
lk = lookup[lookup.synonym_has_code].groupby("code_key").agg(
    lookup_cids=("cid", joined), lookup_parent_cids=("parent_cid", joined), lookup_titles=("title", joined)).reset_index()

title_fields = {"studies.brief_title", "studies.official_title"}
fields_per_trial = trials.groupby(["code_key", "nct_id"]).field.agg(set).reset_index()
fields_per_trial["title_only"] = fields_per_trial.field.apply(lambda f: f <= title_fields)
ac = trials.groupby("code_key").agg(
    aact_trials=("nct_id", "nunique"), aact_fields=("field", joined),
    aact_intervention_types=("intervention_type", joined), aact_first_start=("start_date", "min"),
    aact_last_start=("start_date", "max"), aact_phases=("phase", joined), aact_lead_sponsors=("lead_sponsor", joined),
    aact_as_printed=("code_as_printed", joined), aact_flag=("flag", joined)).reset_index()
ac = ac.merge(fields_per_trial.groupby("code_key").title_only.sum().rename("aact_trials_title_only").reset_index(),
              on="code_key")

def joined_split(s):
    return "; ".join(sorted({c for v in s.dropna() for c in str(v).split("; ") if c}, key=int))


sb = sub_codes.groupby("code_key").agg(
    substance_sids=("sid", "nunique"), substance_sources=("source", joined), substance_cids=("cids", joined_split),
    gtopdb_antibody=("gtopdb_antibody", "any")).reset_index()
ch = chembl.groupby("code_key").agg(
    chembl_ids=("chembl_id", joined), chembl_pref_names=("pref_name", joined),
    chembl_molecule_types=("molecule_type", joined),
    chembl_max_phase=("max_phase", lambda s: pd.to_numeric(s, errors="coerce").max())).reset_index()
inventory = pc.merge(ac, on="code_key", how="outer").merge(sb, on="code_key", how="outer") \
    .merge(lk, on="code_key", how="left").merge(ch, on="code_key", how="left")


in_pubchem = inventory.pubchem_cids.notna() | inventory.lookup_cids.notna() | inventory.substance_sids.notna()
inventory["source"] = "aact_only"
inventory.loc[in_pubchem, "source"] = "pubchem_only"
inventory.loc[in_pubchem & inventory.aact_trials.notna(), "source"] = "both"
inventory["pubchem_via"] = inventory.apply(lambda r: "; ".join(
    [v for v, col in [("search", "pubchem_cids"), ("substance", "substance_sids"), ("lookup", "lookup_cids")]
     if pd.notna(r[col])]), axis=1)
has_cid = inventory.pubchem_cids.notna() | inventory.lookup_cids.notna() | \
    inventory.substance_cids.fillna("").ne("")
inventory["pubchem_structure"] = "not in PubChem"
inventory.loc[inventory.substance_sids.notna(), "pubchem_structure"] = "no: substance only"
inventory.loc[has_cid, "pubchem_structure"] = "yes"
inventory["gtopdb_antibody"] = inventory.gtopdb_antibody.fillna(False).astype(bool)


def modality_flag(r):
    other = sorted({t for t in str(r.chembl_molecule_types or "").split("; ") if t in NON_SMALL_MOLECULE})
    if r.gtopdb_antibody:
        other.append("GtoPdb antibody")
    return f"PubChem structure, but {', '.join(other)}" if r.pubchem_structure == "yes" and other else ""


inventory["modality_flag"] = inventory.apply(modality_flag, axis=1)
inventory["other_lead_sponsors"] = inventory.aact_lead_sponsors.apply(lambda v: "; ".join(
    s for s in str(v).split("; ") if s not in COMPANY_SPONSORS) if pd.notna(v) else "")
inventory["in_token_query"] = inventory.in_token_query.fillna(False).astype(bool)
inventory["flag"] = inventory[["pubchem_flag", "aact_flag"]].apply(lambda r: joined(pd.Series(
    [p for v in r.dropna() for p in v.split("; ")])), axis=1)
inventory = inventory.drop(columns=["pubchem_flag", "aact_flag"])
inventory["aact_trials"] = inventory.aact_trials.astype("Int64")
inventory["aact_trials_title_only"] = inventory.aact_trials_title_only.astype("Int64")
inventory = inventory[["code_key", "source", "pubchem_via", "pubchem_structure", "in_token_query", "pubchem_compounds", "pubchem_parents", "pubchem_cids",
                       "pubchem_parent_cids", "pubchem_titles", "pubchem_as_printed", "substance_sids",
                       "substance_sources", "substance_cids", "gtopdb_antibody", "lookup_cids",
                       "lookup_parent_cids", "lookup_titles", "aact_trials",
                       "aact_trials_title_only", "aact_fields", "aact_intervention_types", "aact_first_start", "aact_last_start", "aact_phases",
                       "aact_lead_sponsors", "other_lead_sponsors", "aact_as_printed", "chembl_ids", "chembl_pref_names",
                       "chembl_molecule_types", "chembl_max_phase", "modality_flag", "flag"]] \
    .sort_values("code_key").reset_index(drop=True)
assert inventory.code_key.is_unique
summary = inventory.source.value_counts().reindex(["both", "pubchem_only", "aact_only"], fill_value=0)
print(f"{len(inventory)} code keys:")
print(summary)
print(pd.crosstab(inventory.pubchem_structure, inventory.source))
print(pd.crosstab(inventory.chembl_molecule_types.fillna("(not in ChEMBL)"), inventory.source))
print(f"modality flags: {inventory.loc[inventory.modality_flag != '', ['code_key', 'modality_flag']].values.tolist()}")
inventory.head()
'''))

cells.append(markdown_cell(r'''
## 8. Summary, ReadMe and export

`summary`: the figures used in the draft findings, computed here rather than by hand. "Candidates" are codes in
AACT registered only as intervention type Drug, with no PubChem structure carrying the code and no ChEMBL record: an
upper bound for small molecules that reached trials without a public structure.

The Excel file gets a ReadMe sheet first (what each sheet holds, the inventory columns, rules, sources), then
summary and the data sheets, with a styled header row, frozen panes, filters and column widths. The CSV files hold
the same tables without layout.
'''))

cells.append(code_cell(r'''
trials_out = trials[["nct_id", "code_key", "code_as_printed", "field", "value", "intervention_type", "brief_title", "phase",
                     "overall_status", "start_date", "lead_sponsor", "flag"]].sort_values(["code_key", "nct_id", "field"])
run = pd.DataFrame([
    {"item": "run_started_utc", "value": RUN_STARTED},
    {"item": "prefix", "value": PREFIX},
    {"item": "pubchem_query", "value": QUERY},
    {"item": "pubchem_compounds", "value": len(cids)},
    {"item": "pubchem_query_original", "value": QUERY_TOKEN},
    {"item": "pubchem_compounds_original", "value": len(token_cids)},
    {"item": "pubchem_code_keys_original", "value": codes.loc[codes.cid.isin(token_cids), "code_key"].nunique()},
    {"item": "pubchem_compounds_without_code", "value": len(no_code)},
    {"item": "pubchem_code_keys", "value": codes.code_key.nunique()},
    {"item": "aact_last_update", "value": AACT_LAST_UPDATE},
    {"item": "aact_pattern", "value": AACT_RE},
    {"item": "aact_fields", "value": "; ".join(label for label, _ in AACT_FIELDS)},
    {"item": "aact_trials", "value": aact_codes.nct_id.nunique()},
    {"item": "aact_code_keys", "value": aact_codes.code_key.nunique()},
    {"item": "aact_values_without_code", "value": len(no_code_values)},
    {"item": "lookup_code_keys_tried", "value": len(lookup_keys)},
    {"item": "lookup_cids_added", "value": lookup.loc[lookup.synonym_has_code, "cid"].nunique()},
    {"item": "lookup_code_keys_with_added_cids", "value": lookup.loc[lookup.synonym_has_code, "code_key"].nunique()},
    {"item": "code_keys_pubchem_via_lookup_only", "value": int((inventory.pubchem_via == "lookup").sum())},
    {"item": "substance_query", "value": QUERY + " (pcsubstance)"},
    {"item": "substance_sids", "value": len(substance_sids)},
    {"item": "gtopdb_antibody_query", "value": GTOPDB_ANTIBODY_QUERY},
    {"item": "gtopdb_antibody_sids", "value": len(gtopdb_antibody_sids)},
    {"item": "substance_code_keys", "value": sub_codes.code_key.nunique()},
    {"item": "substance_code_keys_not_on_compounds", "value": len(set(sub_codes.code_key) - set(codes.code_key))},
    *[{"item": f"pubchem_structure_{v}", "value": int(n)} for v, n in inventory.pubchem_structure.value_counts().items()],
    {"item": "modality_flags", "value": int((inventory.modality_flag != "").sum())},
    {"item": "chembl_used", "value": USE_CHEMBL},
    {"item": "chembl_source", "value": f"IDSM SPARQL {IDSM_SPARQL}, ChEMBL release {CHEMBL_RELEASE}" if USE_CHEMBL else ""},
    {"item": "chembl_code_keys_found", "value": chembl.code_key.nunique()},
    {"item": "chembl_molecules", "value": chembl.chembl_id.nunique()},
    {"item": "code_keys_total", "value": len(inventory)},
    *[{"item": f"code_keys_{st}", "value": int(n)} for st, n in summary.items()],
    {"item": "cache_dir", "value": str(CACHE_DIR)},
])
in_aact = inventory.aact_trials.notna()
no_structure = inventory.pubchem_structure != "yes"
types = inventory.aact_intervention_types.fillna("")
type_group = types.map(lambda v: "Drug only" if v == "DRUG" else "Biological only" if v == "BIOLOGICAL"
                       else "none (title or ID only)" if v == "" else "mixed or other")
candidates = inventory[in_aact & no_structure & (types == "DRUG") & inventory.chembl_ids.isna()]
first_year = pd.to_datetime(candidates.aact_first_start, errors="coerce").dt.year
periods = pd.cut(first_year, [0, 2009, 2014, 2019, 2022, 9999],
                 labels=["up to 2009", "2010-2014", "2015-2019", "2020-2022", "2023 on"]).value_counts(sort=False)
fig = [("Run", "ChEMBL used", f"yes: release {CHEMBL_RELEASE} via IDSM" if USE_CHEMBL else "no: ChEMBL columns empty, candidates not checked against ChEMBL"),
       ("All codes", "code keys", len(inventory)),
       ("All codes", "distinct trials with a code", aact_codes.nct_id.nunique()),
       *[("All codes", f"source: {k}", int(v)) for k, v in summary.items()],
       *[("All codes", f"PubChem structure: {k}", int(v)) for k, v in inventory.pubchem_structure.value_counts().items()],
       ("Codes in AACT", "code keys", int(in_aact.sum())),
       *[("Codes in AACT", f"PubChem structure: {k}", int(v))
         for k, v in inventory[in_aact].pubchem_structure.value_counts().items()],
       *[("Codes in AACT without structure", f"intervention type: {k}", int(v))
         for k, v in type_group[in_aact & no_structure].value_counts().items()],
       ("Codes in AACT without structure", "with a ChEMBL record",
        int(inventory[in_aact & no_structure].chembl_ids.notna().sum())),
       ("Candidates", "code keys (Drug only, no structure, no ChEMBL record)", len(candidates)),
       *[("Candidates", f"PubChem: {k}", int(v)) for k, v in candidates.pubchem_structure.value_counts().items()],
       ("Candidates", "trials", int(candidates.aact_trials.sum())),
       ("Candidates", "in one trial only", int((candidates.aact_trials == 1).sum())),
       *[("Candidates", f"first trial start: {k}", int(v)) for k, v in periods.items()],
       ("Flags", "modality flags", int((inventory.modality_flag != "").sum())),
       ("Flags", "codes with other lead sponsors", int((inventory.other_lead_sponsors != "").sum())),
       ("Flags", "codes with a review flag", int((inventory.flag != "").sum()))]
summary_sheet = pd.DataFrame(fig, columns=["group", "measure", "value"])

readme = [
    ("title", f"Development code inventory: {PREFIX}"),
    ("run", f"{RUN_STARTED} (UTC); AACT last update {AACT_LAST_UPDATE}; "
            + (f"ChEMBL release {CHEMBL_RELEASE} via IDSM" if USE_CHEMBL
               else "ChEMBL NOT used in this run: ChEMBL columns are empty")),
    ("what", f"Every {PREFIX} code key found in PubChem (compounds, substances, name lookup) or in AACT "
             "(ClinicalTrials.gov), with ChEMBL molecule type and GtoPdb antibody flag. One row per code key in "
             "the inventory sheet. The union is codes that surfaced in these sources, not the company's portfolio."),
    ("code", "github.com/kerfors/development-code-archaeology, code_inventory/notebooks/code_inventory.ipynb"),
    ("", ""),
    ("SHEETS", ""),
    ("summary", "Figures used in the draft findings, computed in the notebook."),
    ("inventory", "One row per code key: what each source holds for it."),
    ("trials", "One row per trial, code and AACT field the code was found in."),
    ("compounds", "PubChem compounds from the search: title, InChIKey, parent CID."),
    ("codes", "Codes taken from PubChem compound synonyms, as printed."),
    ("substances", "Codes taken from PubChem substance synonyms, with source and linked CIDs."),
    ("pubchem_lookup", "CIDs added by the PubChem name lookup (not in the search result)."),
    ("chembl", "ChEMBL molecules whose synonyms carry a code."),
    ("aact_no_code", "AACT values matched by the SQL pattern but without a code (expected empty)."),
    ("run", "Queries, counts and settings of this run."),
    ("", ""),
    ("INVENTORY COLUMNS", ""),
    ("source", "both, pubchem_only or aact_only. PubChem = compound search, substances or name lookup."),
    ("pubchem_via", "search, substance, lookup: how the code was found in PubChem."),
    ("pubchem_structure", "yes = a CID carries the code; no: substance only = deposited without structure; "
                          "not in PubChem."),
    ("in_token_query", "The code is on a compound that the original token query also returns."),
    ("pubchem_* / lookup_*", "CIDs, parent CIDs, titles and the code as printed, from the search or the lookup."),
    ("substance_*", "Number of substances (SIDs), their sources and the CIDs they link to."),
    ("gtopdb_antibody", "A Guide to Pharmacology antibody substance carries the code."),
    ("aact_*", "Trials, fields, intervention types, start dates, phases, lead sponsors, code as printed. "
               "aact_trials_title_only = trials where the code is only in a title."),
    ("other_lead_sponsors", f"Lead sponsors other than {'; '.join(COMPANY_SPONSORS)}: licensing, partnering, "
                            "investigator-sponsored trials."),
    ("chembl_*", "ChEMBL ids, preferred names, molecule types (small molecule, antibody, ...), highest phase."),
    ("modality_flag", "PubChem has a structure, but ChEMBL or GtoPdb says it is not a small molecule: "
                      "the structure is a part of the product (for example an ADC payload)."),
    ("flag", "Unusual digit count or text glued to the code: review."),
    ("", ""),
    ("RULES", ""),
    ("names", "A synonym or trial record is a name given by a depositor or sponsor, not evidence of who "
              "conferred the code."),
    ("codes", f"Kept as printed; grouped by a key without separators. {DIGITS[0]}-{DIGITS[1]} digits accepted, "
              f"{USUAL_DIGITS} expected; other lengths are flagged, not dropped."),
    ("AACT", "Searched by prefix pattern in intervention names, other names, titles and secondary IDs. Study codes "
             "that do not contain the development code are not searched."),
    ("modality", "AACT intervention type is the sponsor's label; ChEMBL molecule type is curated but covers "
                 "only part of the codes."),
    ("", ""),
    ("SOURCES", "Each source's own terms of use apply."),
    ("PubChem", "pubchem.ncbi.nlm.nih.gov (PUG REST, E-utilities)"),
    ("AACT", "aact.ctti-clinicaltrials.org (ClinicalTrials.gov)"),
    ("ChEMBL", "www.ebi.ac.uk/chembl, read through IDSM (idsm.elixir-czech.cz), SPARQL over ChEMBL RDF"),
    ("GtoPdb", "www.guidetopharmacology.org (antibody substances in PubChem)"),
]
readme_sheet = pd.DataFrame(readme, columns=["item", "text"])
README_SECTIONS = {"SHEETS", "INVENTORY COLUMNS", "RULES", "SOURCES"}

sheets = {"ReadMe": readme_sheet, "summary": summary_sheet, "inventory": inventory, "trials": trials_out,
          "compounds": compounds, "codes": codes, "substances": sub_codes, "pubchem_lookup": lookup,
          "chembl": chembl, "aact_no_code": no_code_values, "run": run}

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
HEADER_FONT = Font(bold=True, color="FFFFFF")


def layout_table(ws, df):
    for c in ws[1]:
        c.font, c.fill = HEADER_FONT, HEADER_FILL
        c.alignment = Alignment(vertical="top")
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    for i, col in enumerate(df.columns, 1):
        width = max([len(str(col))] + [len(str(v)) for v in df[col].head(1000)])
        ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 8), 50)


def layout_readme(ws):
    ws.delete_rows(1)  # no header row
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 110
    for row in ws.iter_rows():
        a, b = row
        a.font = Font(bold=True)
        b.alignment = Alignment(wrap_text=True, vertical="top")
        a.alignment = Alignment(vertical="top")
        if a.value in README_SECTIONS:
            a.font = Font(bold=True, color="1F4E79", size=12)
    ws["B1"].font = Font(bold=True, size=14)
    ws["A1"].value = None
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


xlsx = OUT_DIR / f"code_inventory_{PREFIX}.xlsx"
with pd.ExcelWriter(xlsx, engine="openpyxl") as xw:
    for name, df in sheets.items():
        df.to_excel(xw, sheet_name=name, index=False)
        if name == "ReadMe":
            layout_readme(xw.sheets[name])
        else:
            layout_table(xw.sheets[name], df)
for name, df in sheets.items():
    if name != "ReadMe":
        df.to_csv(OUT_DIR / f"code_inventory_{PREFIX}_{name}.csv", index=False)
print(f"written {xlsx}")
summary_sheet
'''))

notebook = {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                         "language_info": {"name": "python"}},
            "nbformat": 4, "nbformat_minor": 5}
os.makedirs(os.path.dirname(NOTEBOOK), exist_ok=True)
with open(NOTEBOOK, "w", encoding="utf-8") as f:
    json.dump(notebook, f, indent=1, ensure_ascii=False)
print(f"written {NOTEBOOK} ({len(cells)} cells)")
