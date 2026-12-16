#!/usr/bin/env python3
"""Convert a Google Merchant RSS export to a validated OpenAI JSONL/GZIP snapshot."""
import argparse
import collections
import datetime as dt
import gzip
import html
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

COUNTRIES = "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE CH GB".split()
SELLER = "Oriental Discount"
BRANDS = [
    "Queen Nail Henna", "Henna Nail", "Henna Beauty", "HelloOrient",
    "Sahara Tazarine", "Imperium Paris", "Gris Montaigne", "Blue Heaven",
    "Al Sherifain", "El Nabil", "Note 33", "My Perfumes", "Sarah's Creation",
    "Khadi Herbal", "Amina Marwari", "Golecha", "Kaveri",
    "Neha", "Rimal Silk", "Kokila", "Sansar", "Prem Dulhan", "Amina", "Neeta",
    "Afnan", "Ethnika", "Yari", "Cleopatra", "Dalan", "Satya", "Hashmi",
    "Khojati", "Hemani", "Burphrise", "Momin", "Volaré", "ADN", "SAC",
    "Al Haramain", "Al Aseel", "Lattafa", "Ard Al Zaafaran", "Al Rehab",
]
# For ambiguous branded/packaged products, require explicit override or title evidence.
REVIEW_CATEGORY = re.compile(r"beauté orientale|musc et parfums|bakhour|encens|coffret cadeau musulman|henné & tatoo", re.I)
GENERIC_ACCESSORY = re.compile(r"\b(pochoirs?|tampons?|burettes?|flacons? vides?|tatouages? (?:de|d['’]|éphémère)|porte.encens|encensoir|brûleur|pince à charbon|éponge|gant|pierre ponce)\b", re.I)
SERVICE = re.compile(r"réexpédition de commande|carte cadeau|chèque cadeau|bon d['’]achat|frais de port", re.I)
RESTRICTED = re.compile(r"\b(chicha|hookah|narguilé|tabac|cigarette|vape|complément alimentaire|capsules de nigelle|gélules)\b", re.I)
AVAILABILITY = {"in stock":"in_stock", "out of stock":"out_of_stock", "preorder":"pre_order", "pre order":"pre_order", "backorder":"backorder", "unknown":"unknown"}
class Plain(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.parts=[]; self.hidden=0
    def handle_starttag(self, tag, attrs):
        if tag in ("script","style"): self.hidden+=1
        if tag in ("p","br","div","li","tr","h1","h2","h3"): self.parts.append(" ")
    def handle_endtag(self, tag):
        if tag in ("script","style") and self.hidden: self.hidden-=1
        if tag in ("p","div","li","tr"): self.parts.append(" ")
    def handle_data(self, data):
        if not self.hidden: self.parts.append(data)
def plain(value):
    p=Plain(); p.feed(html.unescape(value or "")); p.close()
    return " ".join("".join(p.parts).split())
def normalize(value): return plain(value).replace("’","'").replace("®","")
def trim(value, n): return value if len(value)<=n else value[:n].rsplit(" ",1)[0] or value[:n]
def valid_url(value):
    u=urllib.parse.urlsplit(value)
    return u.scheme=="https" and u.hostname in ("www.orientaldiscount.net","orientaldiscount.net") and not u.username and not u.password
def money(value):
    if not re.fullmatch(r"\d+(?:\.\d{1,2})? EUR",value or ""): return None
    d=Decimal(value.split()[0])
    return f"{d:.2f} EUR" if d>0 else None
def active_sale(row, now):
    p=money(row.get("sale_price",""))
    if not p or Decimal(p.split()[0])>=Decimal(row["price"].split()[0]): return None
    period=row.get("sale_price_effective_date","")
    if period:
        try:
            a,b=(dt.datetime.fromisoformat(x.replace("Z","+00:00")) for x in period.split("/"))
            if not (a<=now<=b): return None
        except (ValueError,TypeError): return None
    return p
def parse_rows(path):
    root=ET.parse(path).getroot()
    if root.tag.split("}")[-1]!="rss": raise ValueError("Source is not RSS XML")
    rows=[]
    for item in root.findall(".//item"):
        r=collections.defaultdict(list)
        for tag in item: r[tag.tag.split("}")[-1]].append((tag.text or "").strip())
        data={k:v[0] for k,v in r.items()}
        data["images"]=r.get("additional_image_link",[])
        rows.append(data)
    return rows
def detect_brand(r, overrides):
    if r["id"] in overrides: return overrides[r["id"]], "override"
    if r.get("item_group_id") in overrides: return overrides[r["item_group_id"]], "override"
    if r.get("brand"): return plain(r["brand"]), "source"
    title=normalize(r["title"])
    for brand in BRANDS:
        # Exact token boundary; accept hyphen between words.
        pattern=r"(?<!\w)"+r"[\s-]+".join(map(re.escape,brand.split()))+r"(?!\w)"
        if re.search(pattern,title,re.I):
            # SAC is ambiguous in French ("sac") unless product is incense or miswak.
            if brand=="SAC" and not re.search(r"encens|bakhour|bakhoor|miswak",title,re.I): continue
            return brand, "title"
    cat=r.get("product_type","")
    if REVIEW_CATEGORY.search(cat) and not GENERIC_ACCESSORY.search(title): return None,"review"
    # Google explicitly declares no identifiers; generic apparel/accessories only.
    if r.get("identifier_exists","").lower()=="false" and cat and not re.search(r"\bmarque\b",title,re.I):
        return "Sans marque","generic_candidate"
    return None,"review"
def variant_options(row):
    fragment=urllib.parse.unquote(urllib.parse.urlsplit(row["link"]).fragment)
    options={}
    labels={"couleur":"Couleur","taille":"Taille","pointure":"Pointure","ap5_pack":"Pack","option":"Option","senteur":"Senteur","quantite":"Quantité","montant":"Montant"}
    for part in fragment.strip("/").split("/"):
        match=re.fullmatch(r"\d+-([^-]+)-(.+)",part)
        if match:
            name,value=match.groups()
            label=labels.get(name,name.replace("_"," ").capitalize())
            value=value.replace("_"," ").strip()
            if name=="couleur" and row.get("color"): value=plain(row["color"])
            if name=="taille" and row.get("size"): value=plain(row["size"])
            if value: options[label]=value
    if row.get("color") and "Couleur" not in options: options["Couleur"]=plain(row["color"])
    if row.get("size") and not {"Taille","Pointure"}&options.keys(): options["Taille"]=plain(row["size"])
    return options
def convert(rows, overrides, countries, now):
    report=collections.Counter(); held=[]; output=[]; groups=collections.defaultdict(list); seen=set()
    for r in rows:
        try:
            id=r["id"]
            if not id or id in seen: raise ValueError("duplicate or empty ID")
            seen.add(id)
            title=trim(plain(r["title"]),150); desc=trim(plain(r["description"]),5000)
            if "ap5_pack" in urllib.parse.urlsplit(r["link"]).fragment: raise ValueError("internal pack combination requires review")
            if SERVICE.search(title) or RESTRICTED.search(title): raise ValueError("service or restricted category")
            if not title or not desc or not valid_url(r["link"]) or not valid_url(r["image_link"]): raise ValueError("invalid required text or URL")
            price=money(r.get("price",""))
            if not price: raise ValueError("invalid price")
            availability=AVAILABILITY.get(r.get("availability","").lower().replace("_"," "))
            if availability is None: raise ValueError("invalid availability")
            brand, origin=detect_brand(r,overrides)
            if not brand: raise ValueError("brand requires review")
            report["brand_"+origin]+=1
            item={"item_id":id,"title":title,"description":desc,"url":r["link"],"brand":brand,
                  "seller_name":SELLER,"seller_url":"https://www.orientaldiscount.net/",
                  "image_url":r["image_link"],"price":price,"availability":availability,
                  "store_country":"FR","target_countries":countries,"is_eligible_search":True,
                  "is_eligible_checkout":False,"is_ads_eligible":False}
            for sk,dk in (("product_type","product_category"),("condition","condition"),("gender","gender"),("age_group","age_group"),("color","color"),("size","size")):
                if r.get(sk): item[dk]=plain(r[sk])
            pics=list(dict.fromkeys(x for x in r["images"] if valid_url(x) and x!=item["image_url"]))
            if pics: item["additional_image_urls"]=pics
            sale=active_sale(r,now)
            if sale: item["sale_price"]=sale
            # Google MPN can be merchant SKU; don't send without manufacturer verification.
            if r.get("item_group_id"): groups[r["item_group_id"]].append((item,variant_options(r)))
            output.append(item)
        except (KeyError,ValueError) as err:
            reason=str(err).strip("'"); report["excluded_"+reason]+=1
            held.append({"id":r.get("id",""),"title":r.get("title",""),"reason":reason})
    # Never invent a variant value. If source options are ambiguous, keep separate offers and report.
    for group, members in groups.items():
        keys={tuple(sorted(opts)) for _,opts in members}
        combos={tuple(sorted((k,v.casefold()) for k,v in opts.items())) for _,opts in members}
        if len(members)>1 and len(keys)==1 and all(opts for _,opts in members) and len(combos)==len(members) and all(item["item_id"]!=group for item,_ in members):
            for item,opts in members:
                item.update(group_id=group,listing_has_variations=True,variant_dict=opts)
                report["grouped_rows"]+=1
        else: report["ungrouped_variant_rows"]+=len(members)
    report["source_rows"]=len(rows); report["exported_rows"]=len(output); report["excluded_rows"]=len(held)
    return output,dict(report),held

def download(url,path):
    u=urllib.parse.urlsplit(url)
    if u.scheme!="https" or u.hostname not in ("www.orientaldiscount.net","orientaldiscount.net"): raise ValueError("Invalid source host")
    req=urllib.request.Request(url,headers={"User-Agent":"OrientalDiscountCatalogConverter/1.0"})
    with urllib.request.urlopen(req,timeout=90) as response, open(path,"wb") as target:
        if not valid_url(response.geturl()): raise ValueError("Unexpected redirect")
        total=0
        while chunk:=response.read(1024*1024):
            total+=len(chunk)
            if total>100*1024*1024: raise ValueError("Source exceeds 100 MB")
            target.write(chunk)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",type=Path,help="Local test XML; production uses SOURCE_FEED_URL")
    parser.add_argument("--output",type=Path,default=Path("dist"))
    parser.add_argument("--min-rows",type=int,default=6000)
    parser.add_argument("--overrides",type=Path,default=Path("brand_overrides.json"))
    args=parser.parse_args()
    overrides=json.loads(args.overrides.read_text(encoding="utf-8")) if args.overrides.exists() else {}
    countries=os.getenv("TARGET_COUNTRIES"," ".join(COUNTRIES)).split()
    if not countries or any(c not in COUNTRIES for c in countries): raise ValueError("Unsupported configured destination")
    with tempfile.TemporaryDirectory() as tmp:
        source=args.source or Path(tmp)/"source.xml"
        if not args.source:
            url=os.environ.get("SOURCE_FEED_URL")
            if not url: raise ValueError("SOURCE_FEED_URL not configured")
            try: download(url,source)
            except Exception as e: raise RuntimeError("Download failed: "+type(e).__name__) from None
        rows=parse_rows(source)
        if len(rows)<args.min_rows: raise ValueError("Source unusually small; keep last valid snapshot")
        data,summary,held=convert(rows,overrides,countries,dt.datetime.now(dt.timezone.utc))
        if len(data)<args.min_rows or len(data)<len(rows)*0.70: raise ValueError("Too many excluded rows; keep last valid snapshot")
        args.output.mkdir(parents=True,exist_ok=True)
        out=args.output/"catalogue.jsonl.gz"
        with open(out.with_suffix(".tmp"),"wb") as raw, gzip.GzipFile(filename="",mode="wb",fileobj=raw,mtime=0) as gz:
            for item in data: gz.write((json.dumps(item,ensure_ascii=False,separators=(",",":"))+"\n").encode())
        out.with_suffix(".tmp").replace(out)
        with gzip.open(out,"rt",encoding="utf-8") as fh:
            check=[json.loads(line) for line in fh]
        assert len(check)==len(data)==len({r["item_id"] for r in check})
        required={"item_id","title","description","url","brand","seller_name","image_url","price","availability","target_countries","store_country"}
        assert all(required<=r.keys() and all(r[k] for k in required) for r in check)
        (args.output/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        (args.output/"review.json").write_text(json.dumps(held,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(summary,ensure_ascii=False,indent=2))
if __name__=="__main__": main()
