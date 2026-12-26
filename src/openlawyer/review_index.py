"""Link observations to active source pages, never to old task drafts."""
from pathlib import Path
import json

from . import page_review
from .distillation import digest, visual_errors


def screen_sources(media, by_name, raw):
    grouped = {}
    for page in raw:
        grouped.setdefault(page["logical_vol"], []).append(page)
    for path in media:
        vol = by_name[path.name]["logical_vol"]
        rows = grouped.get(vol, [])
        if not rows:
            raise ValueError('图像材料未生成可定位的页')
        for row, profile in zip(rows, page_review.screen_document(path, vol, rows)):
            row['screen'] = profile
            if profile['needs_review']:
                row['visual_flag'] = 'RED'
                row['risk_flags'] = list(row.get('risk_flags',[])) + ['待核图像元素']
            if not row.get('text'):
                row['text'] = '【未获得可用文字，需核对图像】'


def summary(pages):
    scans = [p['screen'] for p in pages if p.get('screen')]
    return dict(expected=len(scans), checked=sum(s['scan_status']=='checked' for s in scans),
                failed=sum(s['scan_status']=='failed' for s in scans),
                candidates=sum(len(s['elements']) for s in scans),
                review_pages=sum(s['needs_review'] for s in scans))


def consistency(pages, plan, inventory):
    from .ocr_engine import IMAGE_SUFFIXES
    vols = {v['logical_vol'] for v in inventory if Path(v['path']).suffix.lower() in ('.pdf',*IMAGE_SUFFIXES)}
    if any(not p.get('screen') for p in pages if p['logical_vol'] in vols):
        return ['历史或缺失的页面检查记录，请在独立工作区重建']
    if plan.get('screening') != summary(pages):
        return ['全量检查统计与实际卷页不符']
    lookup = {(v['logical_vol'],v['pdf_page']):v for v in plan.get('visual_units',[])}
    for p in pages:
        s=p.get('screen')
        if not s:
            continue
        key=p['logical_vol'], p['pdf_page']
        if (key!=(s['logical_vol'],s['pdf_page']) or s['elements']!=lookup.get(key,{}).get('elements',[])
                or (s['needs_review'] and key not in lookup)):
            return ['视觉元素清单与来源不一致']
    return []


def load_index(case):
    db = case/'01_ledger_db'
    def load(path):
        return json.loads(path.read_text(encoding="utf-8"))
    plan = load(db/'distillation_plan.json')
    if (db/'.intake-active').exists() or not plan.get('screening'):
        raise ValueError('正在更新或旧版记录尚未核验')
    inventory = load(case/'volume_map.json')['source_inventory']
    pages = load(case/'00_raw_masked/pages.json')['pages']
    if (digest(pages)!=plan['page_digest'] or digest(inventory)!=plan['inventory_digest']
            or consistency(pages,plan,inventory)):
        raise ValueError('逐页资料与原卷清单不符')
    records=load(db/'distillation_manifest.json')['tasks']
    coords={v['visual_id']:(v['logical_vol'],v['pdf_page']) for v in plan['visual_units']}
    reviews={}
    for t in plan['tasks']:
        rec=records.get(t['task_id'])
        if not rec:
            continue
        rows=rec.get('visual_reviews',[])
        if (rec.get('plan_id')!=plan['plan_id'] or digest(rows)!=rec.get('visual_digest')
                or visual_errors(plan,t,rows)):
            raise ValueError('视觉复核记录无效')
        for r in rows:
            reviews[coords[r['visual_id']]]=r.get('elements',[])
    return pages,reviews,{s['logical_vol']:s for s in inventory}


def alerts(case, issue, cursor=0):
    if not (case/'01_ledger_db/distillation_plan.json').exists():
        return dict(review_alerts=[],review_scope='未建立逐页检查记录')
    try:
        pages,reviews,sources=load_index(case)
        profiles=[p['screen'] for p in pages if p.get('screen')]
        result=page_review.reminders(profiles,reviews,issue)
        if result:
            from .volume_scanner import full_sha256
            for v in {hit['logical_vol'] for hit in result}:
                entry=sources[v]
                if full_sha256(Path(entry['path'])) != entry['sha256']:
                    raise ValueError("来源变化")
        start=max(0,int(cursor))
        end=start+20
        return dict(review_alerts=result[start:end],review_alert_count=len(result),
                    next_review_cursor=end if end<len(result) else None,
                    review_scope='入卷时记录，调图前复验原卷。无命中不代表不存在。')
    except (ValueError,OSError,KeyError,TypeError,AttributeError):
        return dict(review_alerts=[], review_scope='旧库或原始记录异常，先重新核验，禁止推定没有缺口',review_unverified=True)
