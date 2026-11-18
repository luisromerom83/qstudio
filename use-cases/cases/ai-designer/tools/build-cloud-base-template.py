#!/usr/bin/env python3
"""Prints the baseTemplateDrafts payload of one demo vertical (Quadient Cloud MCP).
   python3 tools/build-cloud-base-template.py <Vertical> <band|none>
   band: brand bands from Images/LATAM/Jose Luis Romero/<Vertical>-band.png; none: logo only."""
import json,sys
V="Data⚫Clients⚫Value⚫"
def var(p): return {"segmentType":"Variable","variable":V+p.replace(".","⚫")}
def txt(t): return {"segmentType":"Text","text":t}
def para(segs,style="Normal",align=None):
    p={"paragraphStyle":style,"segments":segs}
    if align: p["textAlign"]=align
    return p
def block(name,paras): return {"blockType":"Simple","blockName":name,"content":paras}
def build(vertical, fill, style=True):
    body={"type":"Dynamic","conditions":[{"page":"Follow-up page","rule":{"type":"Overflow"}}]}
    logo={"type":"image","displayName":"Logo","x":20,"y":12,"width":64,"height":16,"horizontalAlign":"Left",
          "image":{"location":f"map://interactive/Resources/Images/LATAM/Jose Luis Romero/{vertical}.png","metadata":{"width":1200,"height":300,"dpiX":192,"dpiY":192}}}
    sender=[block("Sender",[para([var("Sender.Branch")],"Normal","Right"),
        para([var("Sender.Phone")],"Small Paragraph","Right"),para([var("Sender.Email")],"Small Paragraph","Right")])]
    def band(y,h):
        if fill=="none": return None
        return {"type":"image","displayName":"Brand band","x":20,"y":y,"width":170,"height":h,"preserveAspectRatio":False,
                "image":{"location":f"map://interactive/Resources/Images/LATAM/Jose Luis Romero/{vertical}-band.png","metadata":{"width":16,"height":16}}}
    address=[block("Address",[para([var("Customer.FullName")]),para([var("Address.Line1")]),para([var("Address.Line2")]),
        para([var("Address.ZipCode"),txt(" "),var("Address.City"),txt(", "),var("Address.State")]),para([var("Address.Country")])])]
    ref=[block("Reference",[para([var("Address.City"),txt(", "),var("Document.Date")],align="Right"),
        para([txt("Ref.: "),var("Document.Number")],align="Right")])]
    footer=[block("Footer",[para([var("Sender.Branch"),txt(" · "),var("Sender.Phone"),txt(" · "),var("Sender.Email")],"Small Paragraph",align="Center")])]
    def ftr(): return [band(277,0.8),{"type":"text","displayName":"Footer","x":20,"y":279,"width":170,"height":10,"content":footer}]
    p1={"displayName":"First page","width":210,"height":297,"nextPage":body,"areas":[
        logo,
        {"type":"text","displayName":"Sender","x":110,"y":12,"width":80,"height":16,"content":sender},
        band(32,1.5),
        {"type":"text","displayName":"Address","x":20,"y":45,"width":95,"height":35,"content":address},
        {"type":"text","displayName":"Reference","x":120,"y":45,"width":70,"height":15,"content":ref},
        {"type":"text","displayName":"Body","x":20,"y":90,"width":170,"height":183,"main":True,"documentArea":True,
         "contentId":"Letter Content","flowingToNextPage":True}]+ftr()}
    p2={"displayName":"Follow-up page","width":210,"height":297,"nextPage":body,"areas":[
        {"type":"image","displayName":"Logo","x":20,"y":12,"width":40,"height":10,"horizontalAlign":"Left","image":logo["image"]},
        band(25,1),
        {"type":"text","displayName":"Body","x":20,"y":32,"width":170,"height":241,"documentArea":True,
         "contentId":"Letter Content","flowingToNextPage":True}]+ftr()}
    d={"name":vertical,"folder":"LATAM/Jose Luis Romero/AI","createFolder":True,
       "dataDefinitionPath":f"map://interactive/DataDefinitions/LATAM/Jose Luis Romero/AI/{vertical}.jdd",
       "templateStructure":{"channels":["Print","Email"],"print":{"units":"mm","pageOrder":{"type":"Dynamic","startPage":{"type":"Specific","page":"First page"}},"pages":[p1,p2]}}}
    if style: d["styleDefinitionPath"]="map://interactive/CompanyStyles/Starter Styles.jld"
    return d
def clean(d):
    for p in d["templateStructure"]["print"]["pages"]: p["areas"]=[a for a in p["areas"] if a]
    return d
print(json.dumps(clean(build(sys.argv[1], sys.argv[2])),ensure_ascii=False))
