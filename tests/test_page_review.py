"""Synthetic end-to-end probes. No fixtures or case folders required."""
import importlib.util
import json
import unittest
from unittest.mock import patch

from tests import test_v08_distillation as earlier
from openlawyer import page_review as core
from openlawyer.ledger_engine import assert_l2_complete
from openlawyer.mcp_server import tool_search_evidence, tool_inspect_visual_pages, ToolError

try:
    import pymupdf as pdf
except ImportError:
    pdf = None


class Rules(unittest.TestCase):
    def test_incomplete_pair(self):
        page = dict(elements=[dict(element_id='Ea'), dict(element_id='Eb')])
        item = dict(element_id='Ea', status='已提取', finding='可见圆形印迹')
        self.assertTrue(core.review_errors(page, [item]))
        self.assertTrue(core.review_errors(page, [item, item]))
        self.assertTrue(core.review_errors(page, [item, dict(item, element_id='Eb', status='尚未检查')]))
        self.assertTrue(core.review_errors(page, [item, dict(item, element_id='Eb', status='部分提取')]))
        self.assertFalse(core.review_errors(page, [item, dict(item, element_id='Eb', status='部分提取',
                                                             reason='墨迹重合', action='核对原件')]))

    def test_render_failure_explicit(self):
        data = list(core.screen_document('missing.pdf', '卷1', [dict(pdf_page=1), dict(pdf_page=2)]))
        self.assertEqual([p['scan_status'] for p in data], ['failed'] * 2)
        self.assertTrue(all(p['needs_review'] for p in data))

    def test_neutral_core(self):
        import ast, inspect
        for mod in (core, __import__('openlawyer.distillation', fromlist=['attach_plan'])):
            for n in ast.walk(ast.parse(inspect.getsource(mod))):
                if isinstance(n, ast.ImportFrom):
                    self.assertNotIn(n.module, ['masker','privacy','mcp_server'])


@unittest.skipUnless(pdf, 'install the vision extra')
class Intake(unittest.TestCase):
    setUp = earlier.RefreshTests.setUp
    ingest = earlier.RefreshTests.ingest
    submit = earlier.RefreshTests.submit

    def setUp(self):
        earlier.RefreshTests.setUp(self)
        doc = pdf.open()
        self.file = self.src / '卷1.pdf'
        for i in range(4):
            p = doc.new_page(width=500, height=720)
            p.insert_text((42,65), '第%d页为演示模拟记录，正文采用完整的中文印刷文字，供本地检查页面与核对来源使用。'%i,fontname='china-s')
            if i in (1,3):
                p.draw_polyline([(44,480),(120,420),(85,491),(180,440),(170,465)],width=2)
            if i in (2,3):
                p.draw_circle((414,446),46,color=(.88,0,0),width=2)
            if i == 3:
                p.set_rotation(90)
        doc.save(str(self.file))
        doc.close()

    def reviews(self):
        return [dict(visual_id=v['visual_id'], method='manual', location='下方', kind='核图',
                     description='可见图形', review='核对扫描件',
                     elements=[dict(element_id=e['element_id'], status='部分提取', finding='仅见轮廓',
                                    reason='细节不清', action='检查原件') for e in v['elements']])
                for v in self.plan['visual_units']]

    def test_acceptance_and_dispute(self):
        self.ingest()
        vs = {v['pdf_page']: v for v in self.plan['visual_units']}
        self.assertEqual(set(vs), {2,3,4})
        self.assertTrue({'ink','red'} <= {e['kind'] for e in vs[4]['elements']})
        reviews = self.reviews()
        reviews[-1]['elements'].pop()
        self.assertFalse(self.submit(visual_reviews=reviews)['ok'])
        self.assertTrue(self.submit(visual_reviews=self.reviews())['coverage']['ok'])
        from openlawyer.mcp_server import tool_read_l2_chunks
        single=tool_read_l2_chunks(dict(self.args,logical_vol="卷1",pdf_page=4))
        self.assertEqual(len(single["page_checks"][0]["reviews"]),2)
        answer = tool_search_evidence(dict(self.args,query='否认本人签字，怀疑换页'))
        self.assertTrue(any(a['pdf_page']==4 for a in answer['review_alerts']))
        self.assertFalse(tool_search_evidence(dict(self.args,query='租金数额'))['review_alerts'])
        self.assertFalse(list(self.case.rglob('*.png')))
        self.ingest(ingest_mode='append')
        self.assertTrue(self.res['reused_tasks'])
        self.file.write_bytes(b'changed')
        self.assertFalse(assert_l2_complete(self.case)['ok'])

    def test_permission_and_region(self):
        self.ingest()
        v = self.plan['visual_units'][-1]
        opts = dict(self.args, pages=[dict(logical_vol='卷1',pdf_page=4,element_id=v['elements'][0]['element_id'])])
        with self.assertRaises(ToolError):
            tool_inspect_visual_pages(dict(opts,user_confirmed_vision=True))
        intake = self.case / 'intake.json'
        intake.write_text(intake.read_text().replace('MODE_A_ZERO_CLOUD_IMAGE','MODE_B_HYBRID'))
        with self.assertRaises(ToolError):
            tool_inspect_visual_pages(opts)
        opts['user_confirmed_vision'] = True
        self.assertEqual(tool_inspect_visual_pages(opts)['_mcp_image_blocks'][0]['mimeType'], 'image/png')
        opts['pages'][0]['element_id'] = 'unknown'
        with self.assertRaises((ToolError,ValueError)):
            tool_inspect_visual_pages(opts)

    def test_failed_scan_stays_open(self):
        with patch('openlawyer.page_review._open', side_effect=ValueError()):
            self.ingest()
        self.assertEqual(self.res['screening']['failed'],4)
        self.assertFalse(self.submit()['ok'])

    def test_page_coordinates_rotate_and_multiple_candidates(self):
        from openlawyer.volume_scanner import full_sha256
        pages=list(core.screen_document(self.file,'卷1',[dict(pdf_page=n,text='sample') for n in range(1,5)]))
        last=pages[-1]
        self.assertEqual(last['rotation'],90)
        red=next(e for e in last['elements'] if e['kind']=='red')
        data=core.render_region(self.file,full_sha256(self.file),last,red['element_id'])
        pix=pdf.Pixmap(data)
        rgb=pix.samples
        self.assertTrue(any(rgb[i]>rgb[i+1]+90 for i in range(0,len(rgb),3)))
        self.assertLess(pix.width,1200)

    def test_gated_image_flow(self):
        path = self.case/'intake.json'
        path.write_text(path.read_text().replace('MODE_A_ZERO_CLOUD_IMAGE','MODE_B_HYBRID'))
        self.ingest()
        cfg=dict(self.args,user_confirmed_vision=True,pages=[dict(logical_vol='卷1',pdf_page=4)])
        save=dict(cfg,action='save_findings',findings={'text':'检查记录'})
        with self.assertRaises(ToolError):
            tool_inspect_visual_pages(save)
        tool_inspect_visual_pages(cfg)
        with self.assertRaises(ToolError):
            tool_inspect_visual_pages(dict(save,findings={'image':'data:image/png;base64,SAMPLE'}))
        self.assertTrue(tool_inspect_visual_pages(save)['ok'])
        rows=self.reviews()
        rows[-1]['method']='confirmed_vision'
        self.assertTrue(self.submit(visual_reviews=rows)['coverage']['ok'])
        self.assertTrue(tool_inspect_visual_pages(dict(cfg,action='recheck'))['ok'])
        self.file.write_bytes(b'new')
        with self.assertRaises(ToolError):
            tool_inspect_visual_pages(dict(cfg,action='recheck'))

    def test_tamper_and_masks(self):
        (self.case/'本地必脱敏名单.txt').write_text('虚拟姓名甲',encoding='utf8')
        self.ingest()
        r=self.reviews()
        r[0]['elements'][0]['reason']='虚拟姓名甲有异议'
        self.assertTrue(self.submit(visual_reviews=r)['ok'])
        self.assertNotIn('虚拟姓名甲',(self.db/'distillation_manifest.json').read_text())
        path=self.db/'distillation_plan.json'
        changed=json.loads(path.read_text())
        changed['visual_units'][-1]['elements'].pop()
        path.write_text(json.dumps(changed))
        self.assertFalse(assert_l2_complete(self.case)['ok'])
        self.assertTrue(tool_search_evidence(dict(self.args,query='鉴定签字'))['review_unverified'])

    def test_raster_and_overlap(self):
        with pdf.open() as doc:
            canvas=doc.new_page(width=400,height=300)
            canvas.draw_circle((193,63),38,color=(1,0,0),width=3)
            canvas.draw_polyline([(130,222),(179,186),(154,249),(234,188)],width=2)
            image=canvas.get_pixmap().tobytes('png')
        with pdf.open() as doc:
            p=doc.new_page(width=400,height=300)
            p.insert_image(p.rect,stream=image)
            doc.save(str(self.src/'raster.pdf'))
        pages=list(core.screen_document(self.src/'raster.pdf','卷2',[dict(pdf_page=1,text='x',text_source='ocr',
                    ocr_boxes=[dict(bbox=[.1,0,.8,.4])],ocr_confidence=.4)]))
        self.assertTrue({'ink','red','uncertain'} <= {e['kind'] for e in pages[0]['elements']})

    def test_failed_ocr_and_critical_text(self):
        pages=list(core.screen_document(self.file,'卷1',[dict(pdf_page=n,text='合同' if n==1 else '',
                  ocr_status='failed' if n>1 else 'not_run') for n in range(1,5)]))
        self.assertEqual([e['kind'] for e in pages[0]['elements']],['critical'])
        self.assertIn('unread',[e['kind'] for e in pages[1]['elements']])
        r=dict(element_id='M1',kind='页边笔迹',bbox=[0,.6,.1,.1],finding='一条细线',status='已提取')
        self.assertFalse(core.review_errors({'elements':[]},[r]))
        self.assertTrue(core.review_errors({'elements':[]},[dict(r,bbox=[1,1,1,1])]))


class TextAndStorage(unittest.TestCase):
    def test_keep_repeated_only_line(self):
        from openlawyer.ocr_engine import _remove_repeated_margins
        pages=[dict(text='唯一一行') for _ in range(5)]
        _remove_repeated_margins(pages)
        self.assertTrue(all(p['text'] for p in pages))

    def test_cleanup_on_backend_error(self):
        from openlawyer.ocr_engine import OcrEngine
        import sys, types
        engine=OcrEngine()
        created=[]
        def fail(path, numbers, folder):
            created.append(folder)
            (folder/'a.png').write_bytes(b'test')
            raise RuntimeError('synthetic failure')
        with patch('openlawyer.ocr_engine._spec_available',return_value=True), \
                patch('openlawyer.ocr_engine._fitz_module',return_value=object()), \
                patch.object(engine,'_render_pages',side_effect=fail), \
                patch.dict(sys.modules,rapidocr_onnxruntime=types.SimpleNamespace(RapidOCR=object)):
            with self.assertRaises(RuntimeError):
                engine._run_rapidocr('example',[1])
        self.assertTrue(created)
        self.assertFalse(created[0].exists())

    def test_no_dropped_ocr_pages(self):
        import sys,types
        from openlawyer.ocr_engine import OcrEngine
        seen=[]
        def render(path,pages,folder):
            self.assertEqual(len(pages),1)
            seen.append(folder)
            if len(seen)>1:
                self.assertFalse(seen[-2].exists())
            return {pages[0]:(folder/'temp.png',80,120)}
        with patch('openlawyer.ocr_engine._spec_available',return_value=True), \
                patch('openlawyer.ocr_engine._fitz_module',return_value=object()), \
                patch.dict(sys.modules,rapidocr_onnxruntime=types.SimpleNamespace(RapidOCR=lambda:lambda _: ([],0))):
            engine=OcrEngine()
            with patch.object(engine,'_render_pages',side_effect=render):
                records=engine._run_rapidocr('sample',[1,5,9])
        self.assertEqual([p['pdf_page'] for p in records['pages']],[1,5,9])
        self.assertTrue(all(not d.exists() for d in seen))
