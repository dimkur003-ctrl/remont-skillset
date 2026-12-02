"""Сквозной сценарий диалога на копии demo-flat через публичные команды."""
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ReferenceFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.flat = Path(temp.name) / 'flat'
        shutil.copytree(ROOT / 'fixtures/demo-flat', self.flat)

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, str(ROOT / 'core/remont.py'), *map(str, args)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stdout

    def test_brief_to_last_render(self):
        flat = self.flat
        self.cli('brief', 'init', flat)
        first = json.loads(self.cli('brief', 'next', flat, '--json'))
        self.assertIn('цену', first['reference_invitation'])
        self.cli('brief', 'set', flat, '--slot', 'story', '--answer', 'Дома отдыхаем и работаем')
        def block():
            return json.loads(self.cli('brief', 'next', flat, '--json'))['block']['questions']
        before = block()
        self.assertGreater(len(before), 1)
        self.cli('brief', 'set', flat, '--slot', 'household', '--answer', '{"members":[{"name":"Аня"}]}')
        self.assertEqual([q['id'] for q in before[1:]], [q['id'] for q in block()])
        self.cli('brief', 'set', flat, '--slot', 'intervention', '--answer', 'custom:Только кухня')
        self.cli('brief', 'set', flat, '--slot', 'balcony.use', '--answer',
                 '["storage","custom:Зимний сад"]')
        data = json.loads((flat / 'brief.json').read_text())
        self.assertEqual(data['slots']['balcony.use']['answer'], ["storage", "custom:Зимний сад"])
        self.cli('brief', 'render', flat)
        self.assertIn('Только кухня', (flat / 'brief.md').read_text())
        self.cli('brief', 'set', flat, '--slot', 'reference_offer', '--answer', 'Присылаю фото')
        self.assertIsNone(json.loads(self.cli('brief', 'next', flat, '--json'))['reference_invitation'])

        png = flat / 'swatch.png'
        png.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/aroAAAAASUVORK5CYII='))
        def ref(*args):
            return json.loads(self.cli('reference', flat, *args))
        asset = ref('--file', png, '--item', 'F1', '--url', 'https://example.org/sofa',
                    '--price', '18 500 ₽', '--note', 'Сохранить обивку')
        ref('--url', 'https://example.org/palette', '--note', 'Общая палитра')
        self.cli('stage', flat, 'render')
        def pack(room):
            return Path(json.loads(self.cli('renderpack', flat, '--room', room, '--json'))['dir'])
        old = pack('R1')
        prompt = (old / 'prompt.md').read_text()
        for value in ('18 500 ₽', 'Сохранить обивку', 'https://example.org/sofa', 'Общая палитра'):
            self.assertIn(value, prompt)
        self.assertEqual((old / 'references' / asset['image']).read_bytes(), png.read_bytes())
        ref('--url', 'https://example.org/fabric', '--room', 'R1')
        self.cli('renderpack', flat, '--accept', old, code=2)
        rooms = json.loads(self.cli('renderpack', flat, '--list', '--json'))['rooms']
        for room in rooms:
            out = pack(room['id'])
            if room['id'] != 'R1':
                self.assertNotIn('Сохранить обивку', (out / 'prompt.md').read_text())
            review = json.loads(self.cli('renderpack', flat, '--accept', out, '--json'))
            self.assertNotIn(room['id'], review['pending'])
        self.assertEqual(review['next_stage'], 'estimate')
        self.assertFalse(json.loads(self.cli('renderpack', flat, '--list', '--json'))['review']['pending'])
        self.cli('stage', flat, 'estimate')
        self.cli('estimate', 'build', flat)
