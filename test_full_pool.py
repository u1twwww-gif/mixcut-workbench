import copy
import unittest
from collections import Counter

from ai_director import MAX_ASSETS, diversify_story, validate_story


class FullPoolTests(unittest.TestCase):
    def fixture(self, count=28, versions=5, beats=12):
        assets=[{'id':f'a{i}', 'duration':18.0, 'kind':'video',
                 'name':('DEMO-BRAND-A' if i%2 else 'DEMO-BRAND-B')+str(i)} for i in range(count)]
        script=[('hook' if i==0 else 'cta' if i==beats-1 else 'demo',f'Exact script section {i}.')
                for i in range(beats)]
        config={'asset_ids':[a['id'] for a in assets], 'count':versions, 'fps':30,
                'ai_brief':{'target_duration':45, 'script_override':' '.join(text for _,text in script),
                            'facts':'Only use branding from a legacy brief'},
                'narration':{'variant_scripts':False}}
        shots=[{'asset_id':'a0', 'source_start':0, 'source_end':3, 'stage':stage,'narration':text}
               for stage,text in script]
        story={'selling_points':[{'point':'Test','evidence':'fact'}],
               'needs_confirmation':True,
               'asset_notes':[{'asset_id':a['id'], 'description':a['name'],
                               'suitable':a['id']=='a0', 'suggested_stage':'demo'} for a in assets],
               'variants':[{'beats':copy.deepcopy(shots)} for _ in range(versions)]}
        return story,config,assets

    def test_full_coverage_with_brand_mismatch_and_concentrated_layout(self):
        story,config,assets=self.fixture(MAX_ASSETS)
        before=copy.deepcopy(story)
        varied=diversify_story(story,config,assets)
        variants=varied['variants']
        usage=Counter(b['asset_id'] for v in variants for b in v['beats'])
        self.assertEqual(set(usage),set(config['asset_ids']))
        self.assertLessEqual(max(usage.values()),3)
        self.assertEqual(len({v['beats'][0]['asset_id'] for v in variants}),len(variants))
        self.assertTrue(all(v['narration']==config['ai_brief']['script_override'] for v in variants))
        self.assertEqual(story,before)

    def test_fewer_slots_than_assets(self):
        varied=diversify_story(*self.fixture(28,2,3))
        self.assertEqual(len({b['asset_id'] for v in varied['variants'] for b in v['beats']}),6)

    def test_still_images_and_short_sources(self):
        story,config,assets=self.fixture(7,3,3)
        assets[2].update(kind='image',duration=0)
        assets[3].update(duration=.331)
        result=diversify_story(story,config,assets)
        self.assertEqual({b['asset_id'] for v in result['variants'] for b in v['beats']},set(config['asset_ids']))
        for b in (b for v in result['variants'] for b in v['beats'] if b['asset_id']=='a2'):
            self.assertEqual(b['source_start'],0)

    def test_reject_unselected_or_invalid_media_ranges(self):
        story,config,assets=self.fixture(5)
        test=story['variants'][0]['beats'][0]
        test['asset_id']='asset-outside-task'
        with self.assertRaises(ValueError):validate_story(story,config,assets)
        test.update(asset_id='a0',source_end=25)
        with self.assertRaises(ValueError):validate_story(story,config,assets)


if __name__=='__main__':
    unittest.main()
