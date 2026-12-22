"""Read-only checks for portability of the delivered package and pinned examples."""
import hashlib
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

class PackageTests(unittest.TestCase):
    def test_transferred_files_match_manifest(self):
        manifest=json.loads((ROOT/'docs/migration-manifest.json').read_text(encoding='utf-8'))
        for item in manifest['files']:
            with self.subTest(path=item['target']):
                self.assertEqual(sha(ROOT/item['target']),item['sha256'])

    def test_pinned_runs_and_current_archives_match(self):
        files={'brief':'brief.md','topics':'topics.md','facts':'facts.md','explanation':'explanation.md',
               'story':'story-options.md','plain':'script-plain.md','humor':'script-humor.md','final':'final.md'}
        for state_file in (ROOT/'runs').glob('*/state.json'):
            run=state_file.parent
            state=json.loads(state_file.read_text(encoding='utf-8'))
            for stage,meta in [('brief',state['brief'])]+list(state['stages'].items()):
                with self.subTest(run=run.name,stage=stage):
                    self.assertEqual(meta['status'],'current')
                    self.assertEqual(sha(run/files[stage]),meta['sha256'])
                    self.assertEqual(sha(run/meta['archive']),meta['sha256'])
            manifest=json.loads((run/'inputs/skill-manifest.json').read_text(encoding='utf-8'))
            for path,expected in manifest.items():
                self.assertEqual(sha(run/'inputs/skill'/path),expected)

    def test_live_markdown_links_resolve_locally(self):
        for path in ROOT.rglob('*.md'):
            if 'history' in path.relative_to(ROOT).parts:
                continue  # Verbatim snapshots retain the original document's link context.
            for link in re.findall(r'!?\[[^\]]*\]\(([^)]+)\)',path.read_text(encoding='utf-8-sig')):
                link=link.split('#')[0]
                if link and '://' not in link and not link.startswith('mailto:'):
                    with self.subTest(file=path.relative_to(ROOT),link=link):
                        self.assertTrue((path.parent/link).exists())

    def test_meme_catalogs_match_local_files(self):
        for path in (ROOT/'runs').glob('*/inputs/memes/catalog.json'):
            catalog=json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(sha(path.parents[2]/catalog['path']),catalog['sha256'])

if __name__=='__main__':
    unittest.main()
