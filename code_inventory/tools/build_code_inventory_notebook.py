"""Builds code_inventory/notebooks/code_inventory.ipynb.

Inventory of the development codes of one company prefix (first run: AZD) that have surfaced in two public sources:
PubChem (code as a compound synonym, so a structure is public) and AACT (code in a ClinicalTrials.gov record). One row
per code key, with what each source holds for it, plus one row per trial and code. Started 2026-12-02 from Chris
Southan's questions: what share of the AZ portfolio do the 343 PubChem compounds represent, how many AZD codes with a
structure have surfaced, and can the ClinicalTrials.gov "AZD" hits be cleaned up.

Steps 2-4 (synonyms, codes, title/InChIKey/parent) are copied unchanged from
pubchem_codes/notebooks/pubchem_code_synonyms.ipynb; its Wikidata steps are left out. Step 1 uses a wildcard query
as seed, because the original token query misses compounds (ticagrelor); the original is run for comparison.
New: 5. AACT search by prefix, 6. codes in the AACT values, 6b. PubChem name lookup for every code key, 6c. ChEMBL molecule type for every code key,
7. inventory, 8. export.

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
5. AACT: every value with the prefix followed by digits, in `interventions.name`, `intervention_other_names.name`,
   `studies.brief_title`, `studies.official_title` and `id_information.id_value`; with study phase, status, start
   date and lead sponsor.
6. Codes extracted from the AACT values with the same expression as in step 3.
   6b. PubChem name lookup for every code key, for compounds the search misses.
   6c. ChEMBL molecule type for every code key (modality: small molecule, antibody, oligonucleotide, ...).
7. Inventory, one row per code key: PubChem CIDs and parents, AACT trials, fields, dates, sponsors, flags.
8. Export to Excel and CSV.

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
- Every PubChem and ChEMBL request is cached in `code_inventory/output/cache/` (one JSON per request). Delete a file
  to refresh it.
  AACT is queried live; its last update date is recorded in the run sheet.

### Outputs (git-ignored, `code_inventory/output/`)

`code_inventory_<PREFIX>.xlsx` with sheets inventory, trials, compounds, codes, pubchem_lookup, chembl, aact_no_code,
run;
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

PREFIX = "AZD"
QUERY = f'({PREFIX}*[Synonym]) NOT impurity'  # wildcard: finds compounds the token query misses (e.g. ticagrelor)
QUERY_TOKEN = f'("{PREFIX}"[Synonym]) NOT impurity'  # Chris Southan's original query, run for comparison
CODE_RE = re.compile(rf"(?<![A-Z0-9]){PREFIX}[- ]?(\d{{3,6}})([A-Z]*)(?![0-9])", re.IGNORECASE)
USUAL_DIGITS = 4  # AZD codes are AZD + 4 digits; other lengths are flagged for review
# One trailing letter is part of the code (AZD0530d). A longer letter run (AZD-1152HQPA, AZD0530difumarate) is not
# taken into the code; it is recorded in the flag as "followed by ..." for review.
# AACT prefilter (PostgreSQL, case-insensitive); codes are then taken from the values with CODE_RE
AACT_RE = rf"(^|[^a-z0-9]){PREFIX.lower()}[- ]?[0-9]{{3,6}}"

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
RETRY_CODES = {429, 502, 503, 504}
RETRY_PAUSES = [5, 15, 45]
BATCH = 100  # CIDs per PUG REST POST
CHEMBL = "https://www.ebi.ac.uk/chembl/api/data"
CHEMBL_BATCH = 30  # code keys per ChEMBL request (three spellings each)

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
def esearch(term):
    params = urllib.parse.urlencode({"db": "pccompound", "term": term, "retmax": 100000, "retmode": "json"})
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

Every code key from PubChem (step 3) or AACT (step 6) is looked up by name (PUG REST `compound/name/<name>/cids`),
as the key and with a hyphen after the prefix. The search in step 1 does not find every compound that carries a
code: for AZD6140 it gives ticagrelor-d4 and an unnamed record, while the name lookup gives ticagrelor (CID 9871419).
Only CIDs not already in the seed are kept (`added_by_lookup`). A hit counts only when one of the compound's synonyms
carries the code key (checked with `CODE_RE`); other hits are listed for review. Parent CIDs as in step 4.
'''))

cells.append(code_cell(r'''
lookup_keys = sorted(set(aact_codes.code_key) | set(codes.code_key))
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
often registered as "Drug". ChEMBL's curated `molecule_type` (Small molecule, Antibody, Protein, Oligonucleotide,
Unknown, ...) gives the modality where ChEMBL has the code. Every code key is searched as an exact synonym in three
spellings (key, hyphen, space after the prefix), in batches. Returned molecules are mapped back to code keys with
`CODE_RE` over their synonyms and preferred name. A code key without a ChEMBL hit is a result too: not in ChEMBL.
'''))

cells.append(code_cell(r'''
def spellings(key):
    rest = key[len(PREFIX):]
    return [key, f"{PREFIX}-{rest}", f"{PREFIX} {rest}"]


def keys_in(text):
    found = set()
    for m in CODE_RE.finditer(text or ""):
        letters = m.group(2)
        found.add(code_key(m.group(0) if len(letters) <= 1 else m.group(0)[:-len(letters)]))
    return found


chembl_rows = []
for batch in chunks(lookup_keys, CHEMBL_BATCH):
    params = urllib.parse.urlencode({
        "molecule_synonyms__molecule_synonym__in": ",".join(s for k in batch for s in spellings(k)),
        "only": "molecule_chembl_id,pref_name,molecule_type,max_phase,molecule_hierarchy,molecule_synonyms",
        "limit": 1000})
    res = fetch_json(f"{CHEMBL}/molecule.json?{params}")
    assert res["page_meta"]["next"] is None, f"more than one page for batch starting {batch[0]}"
    for mol in res["molecules"]:
        names = [mol["pref_name"]] + [s["molecule_synonym"] for s in mol["molecule_synonyms"]]
        for k in set().union(*(keys_in(n) for n in names)) & set(batch):
            chembl_rows.append({"code_key": k, "chembl_id": mol["molecule_chembl_id"], "pref_name": mol["pref_name"],
                                "molecule_type": mol["molecule_type"], "max_phase": mol["max_phase"],
                                "parent_chembl_id": (mol["molecule_hierarchy"] or {}).get("parent_chembl_id")})
chembl = pd.DataFrame(chembl_rows, columns=["code_key", "chembl_id", "pref_name", "molecule_type", "max_phase",
                                            "parent_chembl_id"]).drop_duplicates()
print(f"{len(lookup_keys)} code keys searched in ChEMBL; found: {chembl.code_key.nunique()} code keys, "
      f"{chembl.chembl_id.nunique()} molecules")
print(chembl.drop_duplicates("code_key").molecule_type.value_counts(dropna=False))
chembl.head()
'''))

cells.append(markdown_cell(r'''
## 7. Inventory

One row per code key from either source.

- `source`: `both` (PubChem and AACT), `pubchem_only` or `aact_only`. PubChem here means the search (step 1) or the
  name lookup (6b).
- `pubchem_via`: `search`, `lookup` or `search; lookup`.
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

ch = chembl.groupby("code_key").agg(
    chembl_ids=("chembl_id", joined), chembl_pref_names=("pref_name", joined),
    chembl_molecule_types=("molecule_type", joined),
    chembl_max_phase=("max_phase", lambda s: pd.to_numeric(s, errors="coerce").max())).reset_index()
inventory = pc.merge(ac, on="code_key", how="outer").merge(lk, on="code_key", how="left").merge(ch, on="code_key",
                                                                                                 how="left")


in_pubchem = inventory.pubchem_cids.notna() | inventory.lookup_cids.notna()
inventory["source"] = "aact_only"
inventory.loc[in_pubchem, "source"] = "pubchem_only"
inventory.loc[in_pubchem & inventory.aact_trials.notna(), "source"] = "both"
inventory["pubchem_via"] = inventory.apply(lambda r: "; ".join(
    [v for v, col in [("search", "pubchem_cids"), ("lookup", "lookup_cids")] if pd.notna(r[col])]), axis=1)
inventory["in_token_query"] = inventory.in_token_query.fillna(False).astype(bool)
inventory["flag"] = inventory[["pubchem_flag", "aact_flag"]].apply(lambda r: joined(pd.Series(
    [p for v in r.dropna() for p in v.split("; ")])), axis=1)
inventory = inventory.drop(columns=["pubchem_flag", "aact_flag"])
inventory["aact_trials"] = inventory.aact_trials.astype("Int64")
inventory["aact_trials_title_only"] = inventory.aact_trials_title_only.astype("Int64")
inventory = inventory[["code_key", "source", "pubchem_via", "in_token_query", "pubchem_compounds", "pubchem_parents", "pubchem_cids",
                       "pubchem_parent_cids", "pubchem_titles", "pubchem_as_printed", "lookup_cids",
                       "lookup_parent_cids", "lookup_titles", "aact_trials",
                       "aact_trials_title_only", "aact_fields", "aact_intervention_types", "aact_first_start", "aact_last_start", "aact_phases",
                       "aact_lead_sponsors", "aact_as_printed", "chembl_ids", "chembl_pref_names",
                       "chembl_molecule_types", "chembl_max_phase", "flag"]].sort_values("code_key").reset_index(drop=True)
assert inventory.code_key.is_unique
summary = inventory.source.value_counts().reindex(["both", "pubchem_only", "aact_only"], fill_value=0)
print(f"{len(inventory)} code keys:")
print(summary)
print(pd.crosstab(inventory.chembl_molecule_types.fillna("(not in ChEMBL)"), inventory.source))
inventory.head()
'''))

cells.append(markdown_cell("## 8. Export"))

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
    {"item": "chembl_code_keys_found", "value": chembl.code_key.nunique()},
    {"item": "chembl_molecules", "value": chembl.chembl_id.nunique()},
    {"item": "code_keys_total", "value": len(inventory)},
    *[{"item": f"code_keys_{st}", "value": int(n)} for st, n in summary.items()],
    {"item": "cache_dir", "value": str(CACHE_DIR)},
])
sheets = {"inventory": inventory, "trials": trials_out, "compounds": compounds, "codes": codes,
          "pubchem_lookup": lookup, "chembl": chembl, "aact_no_code": no_code_values, "run": run}
xlsx = OUT_DIR / f"code_inventory_{PREFIX}.xlsx"
with pd.ExcelWriter(xlsx) as xw:
    for name, df in sheets.items():
        df.to_excel(xw, sheet_name=name, index=False)
for name, df in sheets.items():
    df.to_csv(OUT_DIR / f"code_inventory_{PREFIX}_{name}.csv", index=False)
print(f"written {xlsx}")
run
'''))

notebook = {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                         "language_info": {"name": "python"}},
            "nbformat": 4, "nbformat_minor": 5}
os.makedirs(os.path.dirname(NOTEBOOK), exist_ok=True)
with open(NOTEBOOK, "w", encoding="utf-8") as f:
    json.dump(notebook, f, indent=1, ensure_ascii=False)
print(f"written {NOTEBOOK} ({len(cells)} cells)")
