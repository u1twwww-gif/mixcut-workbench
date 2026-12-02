import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from ai_director import validate_story
from engine import Renderer, binary, make_plan, probe, validate_config


class ShotTimingTests(unittest.TestCase):
    def setUp(self):
        self.assets=[{'id':str(i),'kind':'video','name':str(i),'duration':12.0,
                      'sha256':str(i)} for i in range(3)]

    def config(self, assets=None, lengths=(None,None,None)):
        assets=assets or self.assets
        config=validate_config({'mode':'ai','asset_ids':['0','1','2'],'duration':9,'count':1,
                                'resolution':360,'fps':30,
                                'ai_brief':{'script_override':'Look here. Follow the demonstration. Try it.'}},assets)
        beats=[]
        for i,(stage, text, span) in enumerate((
                ('hook','Look here.',1.5),('demo','Follow the demonstration.',5.5),('cta','Try it.',2.0))):
            b={'stage':stage, 'narration':text, 'asset_id':str(i), 'source_start':.5, 'source_end':.5+span}
            if lengths[i] is not None:b['shot_duration']=lengths[i]
            beats.append(b)
        raw={'variants':[{'beats':beats}], 'selling_points':[{'point':'Fixture', 'evidence':'test'}],
             'asset_notes':[{'asset_id':a['id']} for a in assets if a['kind']=='video']}
        config['ai_plan']=validate_story(raw,config,assets)
        return config

    def lengths(self, config, assets=None):
        plan=make_plan(config,assets or self.assets,0)
        return [s['duration'] for s in plan['segments']]

    def test_automatic_spans_not_narration_clock(self):
        c=self.config()
        c['ai_scene_times']=[{'start':0,'end':3},{'start':3,'end':6},{'start':6,'end':9}]
        self.assertEqual(self.lengths(c),[1.5,5.5,2.0])

    def test_manual_lock_is_exact_and_other_beats_fill_total(self):
        c=validate_config(self.config(lengths=(None,6.25,None)),self.assets)
        self.assertEqual(c['ai_plan']['variants'][0]['beats'][1]['shot_duration'],6.25)
        plan=make_plan(c,self.assets,0)
        demo=plan['segments'][1]
        self.assertTrue(demo['length_locked'])
        self.assertEqual(demo['frame_count'],round(6.25*30))
        self.assertEqual(demo['start'],.5)
        self.assertEqual(sum(s['frame_count'] for s in plan['segments']),270)

    def test_all_manual_locks_can_match_total(self):
        c=validate_config(self.config(lengths=(1,6.5,1.5)),self.assets)
        self.assertEqual(self.lengths(c),[1,6.5,1.5])

    def test_conflicts_error_before_save_or_render(self):
        with self.assertRaisesRegex(ValueError,'成片总时长不匹配'):
            validate_config(self.config(lengths=(None,9,None)),self.assets)
        with self.assertRaisesRegex(ValueError,'成片总时长不匹配'):
            validate_config(self.config(lengths=(1,5,1)),self.assets)
        c=self.config(lengths=(None,6,None))
        b=c['ai_plan']['variants'][0]['beats'][1]
        b.update(source_start=7,source_end=9)
        with self.assertRaisesRegex(ValueError,'提前源起点'):
            validate_config(c,self.assets)

    def test_real_output_has_exact_video_cuts_and_unchanged_audio_duration(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            test_src='testsrc2=s=180x320:r=30'
            source=root/'source.mp4'
            subprocess.run([binary('ffmpeg'),'-v','error','-y','-f','lavfi','-i',test_src,'-t','8',
                            '-c:v','libx264','-pix_fmt','yuv420p',str(source)],check=True,capture_output=True)
            audio=root/'voice.wav'
            subprocess.run([binary('ffmpeg'),'-v','error','-y','-f','lavfi','-i','sine=f=600:r=48000','-t','9',
                            str(audio)],check=True,capture_output=True)
            assets=[{**a,**probe(source),'path':str(source)} for a in self.assets]
            assets.append({'id':'voice','name':'Voice fixture','kind':'audio','path':str(audio),**probe(audio)})
            c=validate_config({**self.config(assets,lengths=(1,6,2)), 'voice_id':'voice'},assets)
            result=Renderer(threading.Event(),lambda *a:None).render(c,assets,0,root/'render')
            timeline=json.loads(Path(result['timeline']).read_text(encoding='utf-8'))
            self.assertEqual([s['frame_count'] for s in timeline['segments']],[30,180,60])
            self.assertEqual(timeline['overlap'],0)
            output=probe(result['filename'])
            self.assertEqual(output['video_frames'],270)
            self.assertTrue(output['has_audio'])
            self.assertAlmostEqual(output['duration'],9,places=2)


if __name__=='__main__':
    unittest.main()
