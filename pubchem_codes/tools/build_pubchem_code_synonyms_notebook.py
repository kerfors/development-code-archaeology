"""Builds pubchem_codes/notebooks/pubchem_code_synonyms.ipynb.

Development codes of one company prefix (first run: AZD) as PubChem synonyms, matched to Wikidata items, to find
codes of compounds already on Wikidata that have no development code statement (P15001) yet. Started 2026-11-30
from Chris Southan's taster: PubChem Compound search ("AZD"[Synonym]) NOT impurity, 343 compounds.

Steps: 1. PubChem compound search (E-utilities esearch), 2. synonyms per CID, 3. codes extracted from the
synonyms as printed, 4. title, InChIKey and parent CID, 5. Wikidata items by PubChem CID (P662) and InChIKey
(P235), with UNII, INN and existing P15001 values and aliases, 6. comparison: which codes are on Wikidata, which
are candidates, 7. export.

Change this builder, not the notebook. Run: python pubchem_codes/tools/build_pubchem_code_synonyms_notebook.py
"""
import json
import os

NOTEBOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "notebooks", "pubchem_code_synonyms.ipynb")


def markdown_cell(text):
    lines = text.strip("\n").split("\n")
    return {"cell_type": "markdown", "metadata": {}, "source": [l + "\n" for l in lines[:-1]] + [lines[-1]]}


def code_cell(text):
    lines = text.strip("\n").split("\n")
    return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [],
            "source": [l + "\n" for l in lines[:-1]] + [lines[-1]]}


cells = []

cells.append(markdown_cell(r'''
# Development codes as PubChem synonyms, against Wikidata

### Why this notebook exists

Chris Southan's taster (2026-11-30): the PubChem Compound search `("AZD"[Synonym]) NOT impurity` gives 343
compounds whose synonyms carry an AZD code, most with patent, ChEMBL, BindingDB or GtoPdb records. Each hit links a
code to a structure. This notebook asks one question: **for compounds that are already on Wikidata, which of their
development codes are not yet there as development code statements (P15001)?**

### Steps

1. PubChem compound search with the same query (E-utilities `esearch`, database `pccompound`).
2. Synonyms per CID (PUG REST).
3. Codes extracted from the synonyms, kept exactly as printed; a key without separators only for grouping.
4. Title, InChIKey and parent CID per compound (salts point to their parent).
5. Wikidata items found by PubChem CID (P662) or InChIKey (P235), for the compound and its parent; with UNII (P652),
   INN (P2275), existing P15001 values and English aliases.
6. Comparison per code and item: already a P15001 value, only an alias, or a candidate.
7. Export to Excel and CSV.

### Rules

- A PubChem synonym is a depositor's name, not evidence of who conferred the code. Candidates here are for review;
  a Wikidata statement still needs a reference that names the code (decisions D0–D16 in `wikidata/README.md`).
- Codes are kept as printed ("AZD-7295", "AZD7259 TOSYLATE"); the code key (separators removed, upper case) is
  only for grouping and comparison.
- Codes with an unusual number length are kept and flagged, not dropped. One trailing letter is part of the code
  (AZD0530d); a longer letter run straight after the digits (AZD-1152HQPA, AZD0530difumarate) is left out of the
  code and shown in the flag as "followed by ...", for review.
- Every request is cached in `pubchem_codes/output/cache/` (one JSON per request). Delete a file to refresh it.
- Nothing is written to Wikidata from this notebook.

### Outputs (git-ignored, `pubchem_codes/output/`)

`pubchem_code_synonyms_<PREFIX>.xlsx` with sheets compounds, codes, wikidata_items, comparison, run; the same
tables as CSV.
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

PREFIX = "AZD"
QUERY = f'("{PREFIX}"[Synonym]) NOT impurity'
CODE_RE = re.compile(rf"(?<![A-Z0-9]){PREFIX}[- ]?(\d{{3,6}})([A-Z]*)(?![0-9])", re.IGNORECASE)
USUAL_DIGITS = 4  # AZD codes are AZD + 4 digits; other lengths are flagged for review
# One trailing letter is part of the code (AZD0530d). A longer letter run (AZD-1152HQPA, AZD0530difumarate) is not
# taken into the code; it is recorded in the flag as "followed by ..." for review.

REPO_ROOT = Path.cwd().resolve()
while not (REPO_ROOT / ".git").exists():
    assert REPO_ROOT != REPO_ROOT.parent, "run the notebook inside the repository"
    REPO_ROOT = REPO_ROOT.parent
OUT_DIR = REPO_ROOT / "pubchem_codes/output"
CACHE_DIR = OUT_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
PUG = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
WDQS = "https://query.wikidata.org/sparql"
USER_AGENT = "development-code-archaeology/pubchem-code-synonyms (https://github.com/kerfors/development-code-archaeology)"
PAUSE = 0.35  # seconds between uncached requests (NCBI and PubChem fair use)
RETRY_CODES = {429, 502, 503, 504}
RETRY_PAUSES = [5, 15, 45]
BATCH = 100  # CIDs per PUG REST POST
WD_BATCH = 200  # values per SPARQL query
RUN_STARTED = datetime.now(timezone.utc).isoformat(timespec="seconds")
print(f"prefix {PREFIX}; query {QUERY}; cache {CACHE_DIR}")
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

The same query as in PubChem's web interface, through E-utilities. The count must equal the number of CIDs
returned (fail fast otherwise).
'''))

cells.append(code_cell(r'''
params = urllib.parse.urlencode({"db": "pccompound", "term": QUERY, "retmax": 100000, "retmode": "json"})
es = fetch_json(f"{EUTILS}/esearch.fcgi?{params}")["esearchresult"]
cids = sorted(int(c) for c in es["idlist"])
assert int(es["count"]) == len(cids), f"esearch count {es['count']} but {len(cids)} CIDs returned"
print(f"{len(cids)} compounds; query translation: {es['querytranslation']}")
'''))

cells.append(markdown_cell("## 2. Synonyms per CID"))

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
## 5. Wikidata items

Items are found by PubChem CID (P662) or InChIKey (P235), for the compounds and their parents. For each item:
label, UNII (P652), INN (P2275), existing development code statements (P15001) and English aliases that contain
the prefix.
'''))

cells.append(code_cell(r'''
def sparql(query):
    url = f"{WDQS}?" + urllib.parse.urlencode({"query": query, "format": "json"})
    res = fetch_json(url, accept="application/sparql-results+json")
    assert res is not None, "SPARQL returned 404"
    return [{k: v["value"] for k, v in b.items()} for b in res["results"]["bindings"]]


def items_by(prop, values):
    rows = []
    for batch in chunks(sorted(set(values)), WD_BATCH):
        vals = " ".join(f'"{v}"' for v in batch)
        rows += sparql(f"""SELECT ?value ?item WHERE {{ VALUES ?value {{ {vals} }} ?item wdt:{prop} ?value . }}""")
    return pd.DataFrame(rows, columns=["value", "item"])


all_cids = [str(c) for c in cids + parent_cids]
all_keys = list(compounds.inchikey.dropna()) + list(parent_props.inchikey.dropna())
by_cid = items_by("P662", all_cids).rename(columns={"value": "pubchem_cid"})
by_key = items_by("P235", all_keys).rename(columns={"value": "inchikey"})
items = sorted(set(by_cid.item) | set(by_key.item))
print(f"items by CID: {by_cid.item.nunique()}, by InChIKey: {by_key.item.nunique()}, together: {len(items)}")

detail_rows = []
for batch in chunks([i.rsplit("/", 1)[1] for i in items], WD_BATCH):
    vals = " ".join(f"wd:{q}" for q in batch)
    detail_rows += sparql(f"""SELECT ?item ?label
        (GROUP_CONCAT(DISTINCT ?unii; separator="; ") AS ?uniis)
        (GROUP_CONCAT(DISTINCT ?inn; separator="; ") AS ?inns)
        (GROUP_CONCAT(DISTINCT ?dc; separator="; ") AS ?p15001)
        (GROUP_CONCAT(DISTINCT ?alias; separator="; ") AS ?aliases)
        WHERE {{ VALUES ?item {{ {vals} }}
          OPTIONAL {{ ?item rdfs:label ?label . FILTER(LANG(?label) = "en") }}
          OPTIONAL {{ ?item wdt:P652 ?unii }}
          OPTIONAL {{ ?item wdt:P2275 ?inn_ . BIND(STR(?inn_) AS ?inn) }}
          OPTIONAL {{ ?item wdt:P15001 ?dc }}
          OPTIONAL {{ ?item skos:altLabel ?alias . FILTER(LANG(?alias) = "en" && CONTAINS(UCASE(?alias), "{PREFIX}")) }}
        }} GROUP BY ?item ?label""")
wikidata_items = pd.DataFrame(detail_rows, columns=["item", "label", "uniis", "inns", "p15001", "aliases"])
wikidata_items["qid"] = wikidata_items.item.str.rsplit("/", n=1).str[1]
print(f"{len(wikidata_items)} items; with P15001: {(wikidata_items.p15001 != '').sum()}; "
      f"with an INN: {(wikidata_items.inns != '').sum()}")
wikidata_items.head()
'''))

cells.append(markdown_cell(r'''
## 6. Comparison

Each code is tied to the Wikidata items of its compound and of its compound's parent. Per code key and item:

- `on_wikidata`: the item has a P15001 value with the same code key.
- `alias_only`: not a P15001 value, but an English alias with the same code key.
- `candidate`: neither. These are the codes to review for P15001.
- `no_item`: no Wikidata item found for the compound or its parent.

A code key can have different statuses on different items (for example a drug and its salt, or two items for the
same drug). `best_status_for_key` gives the best one, in the order on_wikidata, alias_only, candidate, no_item; the
summary counts code keys by it.
'''))

cells.append(code_cell(r'''
cid_items = pd.concat([by_cid.assign(cid=by_cid.pubchem_cid.astype(int))[["cid", "item"]],
                       by_key.merge(pd.concat([compounds[["cid", "inchikey"]], parent_props[["cid", "inchikey"]]]),
                                    on="inchikey")[["cid", "item"]]]).drop_duplicates()
link = compounds[["cid", "parent_cid"]].copy()
link["via"] = "compound"
par = compounds.loc[compounds.parent_cid != "", ["cid", "parent_cid"]].copy()
par = par.assign(parent=par.parent_cid.str.split("; ")).explode("parent")
par = par[par.parent != par.cid.astype(str)]
rows = [link.merge(cid_items, on="cid")[["cid", "item"]].assign(via="compound"),
        par.assign(pcid=par.parent.astype(int)).merge(cid_items, left_on="pcid", right_on="cid", suffixes=("", "_p"))
           [["cid", "item"]].assign(via="parent")]
code_items = pd.concat(rows).drop_duplicates(["cid", "item"])

comp = codes.groupby(["code_key", "cid"]).agg(code_as_printed=("code_as_printed", lambda s: "; ".join(sorted(set(s)))),
                                             synonyms=("synonym", lambda s: " | ".join(sorted(set(s)))),
                                             flag=("flag", "first")).reset_index()
comp = comp.merge(code_items, on="cid", how="left").merge(wikidata_items, on="item", how="left")


def status(r):
    if pd.isna(r["item"]):
        return "no_item"
    if r["code_key"] in {code_key(v) for v in str(r["p15001"]).split("; ") if v}:
        return "on_wikidata"
    if r["code_key"] in {code_key(v) for v in str(r["aliases"]).split("; ") if v}:
        return "alias_only"
    return "candidate"


comp["status"] = comp.apply(status, axis=1)
comparison = (comp.groupby(["code_key", "item"], dropna=False)
              .agg(qid=("qid", "first"), label=("label", "first"), inns=("inns", "first"), uniis=("uniis", "first"),
                   p15001=("p15001", "first"), aliases=("aliases", "first"), via=("via", lambda s: "; ".join(sorted(set(s.dropna())))),
                   cids=("cid", lambda s: "; ".join(map(str, sorted(set(s))))),
                   code_as_printed=("code_as_printed", lambda s: "; ".join(sorted(set("; ".join(s).split("; "))))),
                   synonyms=("synonyms", "first"), flag=("flag", "first"), status=("status", "first"))
              .reset_index())
PRIORITY = ["on_wikidata", "alias_only", "candidate", "no_item"]
comparison["best_status_for_key"] = comparison.code_key.map(
    comparison.groupby("code_key").status.apply(lambda s: min(s, key=PRIORITY.index)))
comparison = comparison.sort_values(["best_status_for_key", "code_key", "status"],
                                    key=lambda c: c.map(PRIORITY.index) if c.name != "code_key" else c)
print(comparison.drop_duplicates("code_key").best_status_for_key.value_counts().reindex(PRIORITY).rename("code keys").to_string())
print()
print(comparison.status.value_counts().rename("code_key x item").to_string())
comparison[comparison.status == "candidate"].head(30)
'''))

cells.append(markdown_cell("## 7. Export"))

cells.append(code_cell(r'''
run = pd.DataFrame([
    {"item": "run_started_utc", "value": RUN_STARTED},
    {"item": "prefix", "value": PREFIX},
    {"item": "query", "value": QUERY},
    {"item": "compounds", "value": len(cids)},
    {"item": "compounds_without_code", "value": len(no_code)},
    {"item": "code_keys", "value": codes.code_key.nunique()},
    {"item": "parents_outside_result", "value": len(parent_cids)},
    {"item": "compounds_without_parent", "value": len(no_parent)},
    {"item": "wikidata_items", "value": len(wikidata_items)},
    *[{"item": f"code_keys_best_{st}", "value": int((comparison.drop_duplicates("code_key").best_status_for_key == st).sum())}
      for st in PRIORITY],
    {"item": "cache_dir", "value": str(CACHE_DIR)},
])
sheets = {"compounds": compounds, "codes": codes, "wikidata_items": wikidata_items, "comparison": comparison,
          "run": run}
xlsx = OUT_DIR / f"pubchem_code_synonyms_{PREFIX}.xlsx"
with pd.ExcelWriter(xlsx) as xw:
    for name, df in sheets.items():
        df.to_excel(xw, sheet_name=name, index=False)
for name, df in sheets.items():
    df.to_csv(OUT_DIR / f"pubchem_code_synonyms_{PREFIX}_{name}.csv", index=False)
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
