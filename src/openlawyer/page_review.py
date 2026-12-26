"""Local observations and dispute matching. No transport, identities, storage or external model."""
import hashlib
import re
from collections import Counter
from pathlib import Path

STATUS = ("已提取", "部分提取", "已发现但无法识别", "尚未检查", "当前载体无法反映", "经核查未发现")
LIMITS = ["纸张厚度与压痕", "装订及骑缝连续性", "签章真伪及形成顺序"]
KEY = re.compile("合同|协议|签[字名章署]|落款|公章|印章|捺印|盖章|指印|手写|笔录|辨认|送达|鉴定|扣押|借条|收条|借据|收据|骑缝|涂改|清单")
FULL = [0., 0., 1., 1.]


def _open(path):
    try:
        import pymupdf as pdf
    except ImportError:
        import fitz as pdf
    return pdf.open(str(path))


def _groups(points, width, height):
    """Group neighbouring 8px tiles. Thin coloured strokes survive text masking."""
    cells = set(points)
    regions = []
    while cells:
        seed = cells.pop()
        queue, group = [seed], []
        while queue:
            x, y = queue.pop()
            group.append((x, y))
            for i in range(x-1, x+2):
                for j in range(y-1, y+2):
                    if (i,j) in cells:
                        cells.remove((i,j))
                        queue.append((i,j))
        if sum(points[c] for c in group) < 7:
            continue
        xs, ys = zip(*group)
        left, top = max(min(xs)*8-4,0), max(min(ys)*8-4,0)
        right, bottom = min(max(xs)*8+12,width), min(max(ys)*8+12,height)
        regions.append([round(v,6) for v in (left/width,top/height,(right-left)/width,(bottom-top)/height)])
    return sorted(regions, key=lambda b:(b[1],b[0]))


def _detect(page, row):
    rect = page.rect
    factor = min(1.25, 1400/max(rect.width, rect.height))
    try:
        import pymupdf as pdf
    except ImportError:
        import fitz as pdf
    pix = page.get_pixmap(matrix=pdf.Matrix(factor,factor), alpha=False)
    w,h = pix.width,pix.height
    if pix.n != 3 or min(w,h) < 2:
        raise ValueError('unsupported render')
    mask = bytearray(w*h)
    def cover(x,y,dx,dy):
        l,r = max(0,int(x*w)-1), min(w,int((x+dx)*w)+2)
        if r > l:
            for k in range(max(0,int(y*h)-1), min(h,int((y+dy)*h)+2)):
                mask[k*w+l:k*w+r] = b'\1'*(r-l)
    def coords(box):
        region = (pdf.Rect(box) * page.rotation_matrix) & rect
        return [round(v,6) for v in (region.x0/rect.width,region.y0/rect.height,
                                     region.width/rect.width,region.height/rect.height)]
    for word in page.get_text('words'):
        cover(*coords(word[:4]))
    for line in row.get("ocr_boxes") or []:
        if len(line.get("bbox") or []) == 4:
            cover(*line["bbox"])
    samples = pix.samples
    red,ink = Counter(),Counter()
    for y in range(0,h,2):
        for i in range(w*y, w*(y+1),2):
            r,g,b = samples[3*i:3*i+3]
            if r > 85 and r-max(g,b) > 36:
                red[(i%w//8,y//8)] += 1
            elif not mask[i] and (r+g+b < 520 or max(r,g,b)-min(r,g,b) > 60):
                ink[(i%w//8,y//8)] += 1
    signals = []
    for kind, counter in [('red',red),('ink',ink)]:
        boxes = _groups(counter,w,h)
        signals.extend((kind,b) for b in boxes[:24])
        if len(boxes)>24:
            signals.append(('overflow', FULL))
    if page.parent.is_pdf:
        images = [coords(i['bbox']) for i in page.get_image_info()]
        visible = [b for b in images if b[2]*b[3] > .0001]
        signals.extend(('image',b) for b in visible[:12] if b[2]*b[3] < .85)
        if len(visible)>12:
            signals.append(('overflow',FULL))
        if page.get_drawings() and not signals:
            signals.append(('drawing',FULL))
        if page.first_annot or page.first_widget:
            signals.append(('annotation',FULL))
    else:
        signals.append(('image',FULL))
    if KEY.search(str(row.get('text',''))+' '+str(row.get('original_filename',''))):
        signals.append(('critical',FULL))
    if not str(row.get('text') or '').strip() or row.get('ocr_status') in ('failed','empty'):
        signals.append(('unread',FULL))
    if row.get('ocr_confidence') is not None and row['ocr_confidence'] < .65:
        signals.append(('uncertain',FULL))
    if not signals and (row.get('visual_flag')=='RED' or row.get('is_chat_screenshot')):
        signals.append(('context',FULL))
    return signals


def screen_document(path, logical_vol, rows):
    """Yield one record per expected physical page, including render failures."""
    try:
        doc = _open(path)
    except Exception:
        doc = None
    try:
        for row in rows:
            n = row['pdf_page']
            source = row.get('text_source','unknown')
            state = row.get('ocr_status') or ('not_run' if source!='ocr' else
                    ('ok' if row.get('text') else 'empty'))
            record = dict(logical_vol=logical_vol,pdf_page=n,rotation=None,size=None,scan_status='failed',
                          text_source=source,ocr_backend=row.get('ocr_backend'),ocr_status=state,
                          ocr_confidence=row.get('ocr_confidence'),limitations=list(LIMITS))
            try:
                if doc is None or doc.page_count != len(rows):
                    raise ValueError('page count')
                page = doc[n-1]
                record.update(rotation=page.rotation, size=[page.rect.width,page.rect.height])
                pairs = _detect(page,row)
                record['scan_status']='checked'
            except Exception:
                pairs = [('uninspected',FULL)]
            record['elements'] = [dict(element_id='E'+str(i),kind=k,bbox=b,status=STATUS[3])
                                  for i,(k,b) in enumerate(pairs,1)]
            record['needs_review']=bool(pairs)
            yield record
    finally:
        if doc is not None:
            doc.close()


def review_errors(page, elements):
    required = {e['element_id'] for e in page.get('elements',[])}
    if not isinstance(elements,list) or not all(isinstance(e,dict) and isinstance(e.get('element_id'),str)
                                                for e in elements):
        return ['缺少逐元素复核数组']
    keys = {e['element_id'] for e in elements}
    if not required <= keys or len(keys)!=len(elements):
        return ['视觉元素漏核、重复或编号错误']
    for e in elements:
        if e['element_id'] not in required and not valid_addition(e):
            return ['补录元素须另编 M 号并给出类型及有效坐标']
        status = e.get('status')
        fields = ['finding'] if status in (STATUS[0], STATUS[5]) else ['finding','reason','action']
        if status not in STATUS or status==STATUS[3] or any(not isinstance(e.get(f),str) or
                e[f].strip() in ('','待补','待核','TODO','占位') for f in fields):
            return ['逐元素说明结果，未完全提取的须写原因与复核动作']
    return []


def valid_addition(e):
    box=e.get('bbox')
    return (re.fullmatch(r'M[1-9][0-9]*',e['element_id']) and isinstance(e.get('kind'),str)
            and e['kind'].strip() and isinstance(box,list) and len(box)==4
            and all(type(i) in (float,int) and 0<=i<=1 for i in box)
            and min(box[2:])>0 and box[0]+box[2]<=1.00001 and box[1]+box[3]<=1.00001)


def reminders(pages, reviews, issue):
    """reviews is keyed by (logical_vol,pdf_page). Never infer a physical negative."""
    alerts=[]
    physical = re.search('纸[张质]|厚度|压痕|装订|换页|骑缝|抽页|缺页|拼接|完整性|墨[水迹]|形成时间|先签|先盖|先印|先写',issue)
    sign = re.search('代签|签[字名章署]|笔迹|手写|冒签|亲签|按印|捺印|指印',issue)
    seal = re.search('公章|印章|签章|用印|盖章|印文|印鉴|印泥|骑缝',issue)
    general = re.search('伪造|真伪|真实性|篡改|涂改|原件|变造|图像|照片|辨认|截图|漏识|漏提|模糊',issue)
    if not (physical or sign or seal or general):
        return []
    for p in pages:
        vol,n=p['logical_vol'],p['pdf_page']
        rows = reviews.get((vol,n),[])
        by_id = {e['element_id']:e for e in rows}
        candidates = p['elements']+[e for e in rows if e['element_id'].startswith('M')]
        if physical or general or p['scan_status']=='failed':
            alerts.append(dict(logical_vol=vol,pdf_page=n,kind='physical',status=STATUS[4],
                reason='当前载体不足以确认纸张厚度、压痕、印迹先后或跨页连续性',
                action='调原件比对纸张、装订及相邻页边缘' if physical else '核实原件、来源及形成过程'))
        matches=0
        for item in candidates:
            kind=item['kind']
            if not (general or physical or (sign and kind!='red') or (seal and kind!='ink')):
                continue
            review=by_id.get(item['element_id'],{})
            state=review.get('status',STATUS[3])
            if state == STATUS[5] and not general:
                continue
            matches+=1
            note = '需核签章真伪及形成过程' if review else '候选区域尚未复核'
            if physical:
                note += '。骑缝连续性、纸质和压痕须核原件'
            alerts.append(dict(logical_vol=vol,pdf_page=n,kind=kind,element_id=item['element_id'],
                 bbox=item['bbox'],status=state,reason=review.get('reason') or note,
                 action=review.get('action') or '结合全页核对纸质原件及同期样本'))
        if not matches and (sign or seal) and not physical:
            alerts.append(dict(logical_vol=vol,pdf_page=n,kind='scope',status=STATUS[4],
                reason='自动初筛不能排除遗漏或证明真伪', action='优先核查原件签署栏、落款和页边'))
    # Group carrier limitations per document. Keep exact page numbers for every positive hit.
    detailed, by_volume = [], {}
    for hit in alerts:
        if hit['kind'] not in ('scope','physical'):
            detailed.append(hit)
            continue
        key=hit['logical_vol'],hit['kind']
        slot=by_volume.setdefault(key,dict(hit,scope='document'))
        slot['pdf_page_end']=max(slot.get('pdf_page_end',0),hit['pdf_page'])
    matched={a['logical_vol'] for a in detailed}
    return detailed+[v for (vol,k),v in by_volume.items() if k!='scope' or vol not in matched]


def render_region(path, fingerprint, page, element_id):
    from .volume_scanner import full_sha256
    region = next((e['bbox'] for e in page['elements'] if e['element_id']==element_id),None)
    if not region or full_sha256(Path(path))!=fingerprint:
        raise ValueError('元素不存在或原卷已变化')
    with _open(path) as doc:
        p=doc[page['pdf_page']-1]
        if p.rotation!=page['rotation'] or [p.rect.width,p.rect.height]!=page['size']:
            raise ValueError('原卷几何信息不符')
        x,y,w,h=region
        clip=p.rect.__class__(x*p.rect.width,y*p.rect.height,(x+w)*p.rect.width,(y+h)*p.rect.height)
        image=p.get_pixmap(dpi=min(300,max(1,int(3600*72/max(clip.width,clip.height)))),clip=clip,alpha=False)
        return image.tobytes('png')
