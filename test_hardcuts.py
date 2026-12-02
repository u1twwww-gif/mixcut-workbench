"""Real moving-frame regressions: native speed, exact cuts, no synthetic frozen tails."""
import json,subprocess,tempfile,threading,unittest
from pathlib import Path
from engine import Renderer,binary,probe,validate_config,make_plan
from ai_director import validate_story


class HardCutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory(prefix='hardcut-real-');cls.root=Path(cls.temp.name);cls.assets=[]
        for i,hue in enumerate((0,120)):
            path=cls.root/f'moving-{i}.mp4'
            subprocess.run([binary('ffmpeg'),'-v','error','-y','-f','lavfi','-i','testsrc2=s=320x180:r=30',
                            '-vf',f'hue=h={hue}','-t','10','-c:v','libx264','-pix_fmt','yuv420p',
                            '-colorspace','bt709' if i==0 else 'smpte170m',str(path)],check=True,capture_output=True)
            cls.assets.append({'id':f'source{i}','name':path.name,'kind':'video','path':str(path),'sha256':str(i),**probe(path)})
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()
    def config(self):
        config=validate_config({'asset_ids':[a['id'] for a in self.assets],'mode':'ai','duration':9,'count':1,'resolution':360,'fps':30,
                                'transition':'slideleft','ai_brief':{'target_duration':9}},self.assets)
        beats=[{'asset_id':self.assets[i%2]['id'],'source_start':start,'source_end':start+.5,'stage':stage,'reason':'Test exact native frames','narration':text}
               for i,(start,stage,text) in enumerate(((8.5,'hook','Watch this now.'),(2,'demo','See this work.'),(5,'cta','Make it yours.')))]
        raw={'narration':' '.join(b['narration'] for b in beats),'product_summary':'Fixture','selling_points':[{'point':'Fixture','evidence':'Test','confidence':'confirmed'}],
             'asset_notes':[{'asset_id':a['id'],'description':'Moving test pattern','suitable':True,'suggested_stage':'demo'} for a in self.assets],
             'uncertainties':[],'variants':[{'title':'Hard cut','angle':'No pause','beats':beats}]}
        config['ai_plan']=validate_story(raw,config,self.assets);return config
    def test_34_native_plan_no_hold_and_no_overlap(self):
        config=self.config();plan=make_plan(config,self.assets,0)
        self.assertEqual(config['transition'],'none');self.assertEqual(plan['overlap'],0)
        self.assertEqual(sum(s['frame_count'] for s in plan['segments']),270)
        self.assertEqual([s['speed'] for s in plan['segments']],[1,1,1])
        for s in plan['segments']:
            self.assertAlmostEqual(s['source_end']-s['start'],s['duration']);self.assertLessEqual(s['source_end'],10)
    def test_35_real_frame_boundaries_and_no_frozen_tail(self):
        config=self.config();commands=[]
        class RecordingRenderer(Renderer):
            def run(this,args,*rest):commands.append(args);return super().run(args,*rest)
        result=RecordingRenderer(threading.Event(),lambda *args:None).render(config,self.assets,0,self.root/'real-output')
        flat=' '.join(' '.join(c) for c in commands)
        for forbidden in ('tpad','xfade','acrossfade','-stream_loop'):self.assertNotIn(forbidden,flat)
        info=probe(result['filename']);self.assertEqual(info['video_frames'],270);self.assertAlmostEqual(info['duration'],9,places=1)
        raw=subprocess.run([binary('ffmpeg'),'-v','error','-i',result['filename'],'-vf','scale=64:64,format=rgb24','-f','rawvideo','pipe:1'],check=True,capture_output=True).stdout
        size=64*64*3;frames=[raw[i:i+size] for i in range(0,len(raw),size)];self.assertEqual(len(frames),270)
        diffs=[sum(abs(a-b) for a,b in zip(left,right))/size for left,right in zip(frames,frames[1:])]
        run=longest=0
        for difference in diffs:
            run=run+1 if difference<.12 else 0;longest=max(longest,run)
        self.assertLessEqual(longest,1,'Moving input must not acquire a frozen tail')
        self.assertGreater(diffs[89],5,'Cut occurs exactly at frame 90, without blending')
        self.assertGreater(diffs[179],5,'Cut occurs exactly at frame 180, without blending')
        timestamp=json.loads(subprocess.run([binary('ffprobe'),'-v','error','-select_streams','v:0','-show_frames','-show_entries','frame=best_effort_timestamp_time','-of','json',result['filename']],check=True,capture_output=True).stdout)
        times=[float(f['best_effort_timestamp_time']) for f in timestamp['frames']]
        self.assertTrue(all(abs(b-a-1/30)<.00002 for a,b in zip(times,times[1:])))
        print('Mixed-color-metadata moving-frame QA: 270 frames, hard cuts at 90/180, max repeated-frame run',longest,flush=True)
    def test_36_short_source_uses_bounded_real_shots(self):
        assets=[{**a,'duration':.8,'video_duration':.8} for a in self.assets]
        config=self.config();plan=make_plan(config,assets,0)
        self.assertGreater(len(plan['segments']),3);self.assertEqual(sum(s['frame_count'] for s in plan['segments']),270)
        for s in plan['segments']:
            self.assertEqual(s['speed'],1);self.assertGreaterEqual(s['start'],0);self.assertLess(s['source_end'],.801)


if __name__=='__main__':unittest.main(verbosity=2)
