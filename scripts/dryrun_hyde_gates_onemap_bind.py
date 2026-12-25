import json,re,sys,urllib.request,urllib.parse,collections
S='/Users/cashhigh/.hermes/cache/scratch/'
B="https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/0/query"
def fetch(c):
    out=[];off=0
    while True:
        q=urllib.parse.urlencode(dict(where=f"cntyname='{c}'",outFields="parno,ownname,ownname2,mailadd,mcity,mstate,mzip,landval,parval,gisacres,legdecfull,subdivisio,siteadd",returnGeometry="false",resultOffset=off,resultRecordCount=2000,orderByFields="objectid",f="json"))
        d=json.load(urllib.request.urlopen(B+"?"+q,timeout=90));f=d.get("features",[])
        out+= [x["attributes"] for x in f];off+=len(f)
        if not f or not d.get("exceededTransferLimit"):break
    return out
P={c:fetch(c) for c in('Hyde','Gates')}
json.dump(P,open(S+'hg_parcels.json','w'))
def norm(s):
    s=re.sub(r'[^A-Z0-9 ]',' ',(s or '').upper())
    s=re.sub(r'\b(JR|SR|II|III|IV|ET|AL|ETAL|ETUX|ETVIR|HEIRS|OF|EST|ESTATE|LLC|INC|THE|TRUSTEE|TRUST)\b',' ',s)
    return ' '.join(sorted(s.split()))
def acres(t):
    m=re.findall(r'(\d+(?:\.\d+)?)\s*(?:AC|ACRE|ACRES|A\b)',(t or '').upper())
    return [float(x) for x in m]
idx={c:collections.defaultdict(list) for c in P}
for c,l in P.items():
    for a in l:
        for n in (a['ownname'],a['ownname2']):
            if n: idx[c][norm(n)].append(a)
rows=json.load(open(S+'hg_rows.json'))
res=collections.Counter()
for x in rows:
    v=list(x.values());c,src,own,leg=v[0],v[1].split('.')[-1][:8],v[2],v[3]
    m=idx[c].get(norm(own),[])
    ac=acres(leg)
    if not m: res[(c,src,'no_owner_match')]+=1;continue
    # corroborate
    good=[a for a in m if ac and a['gisacres'] and any(abs(a['gisacres']-k)<=max(.15*k,.3) for k in ac)]
    if len(m)==1 and good: k='unique_owner+acre'
    elif len(good)==1: k='owner+acre_disambiguated'
    elif len(m)==1: k='unique_owner_only(name-only, hold)'
    else: k='ambiguous_%s'%('multi_acre' if len(good)>1 else 'no_corrob')
    res[(c,src,k)]+=1
    if k in('unique_owner+acre','owner+acre_disambiguated'):
        a=(good or m)[0];res[(c,src,'  -> has_mail')]+=bool(a['mailadd'])
for k,n in sorted(res.items()):print(k,n)
