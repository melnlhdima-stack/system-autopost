import io
import json
import unittest
from unittest.mock import patch

from PIL import Image
from werkzeug.datastructures import FileStorage

import ai_import
import ai_usage


class ImageTests(unittest.TestCase):
    def test_actual_image_is_reencoded_without_metadata(self):
        stream = io.BytesIO()
        image = Image.new('RGBA', (16, 10), (0, 0, 0, 0))
        image.save(stream, format='PNG')
        stream.seek(0)
        payload = ai_import.normalized_image(FileStorage(stream, filename='sample.txt'))
        with Image.open(io.BytesIO(payload)) as result:
            self.assertEqual(result.format, 'JPEG')
            self.assertEqual(result.getpixel((0, 0)), (255, 255, 255))
            self.assertFalse(result.getexif())

    def test_invalid_bytes_and_limits(self):
        for payload in (b'<svg/>', b'', b'x' * (ai_import.FILE_LIMIT + 1)):
            with self.subTest(size=len(payload)), self.assertRaises(ai_import.ImportErrorMessage):
                ai_import.normalized_image(FileStorage(io.BytesIO(payload), filename='fake.jpg'))


class AnalyzeTests(unittest.TestCase):
    @patch.dict('os.environ', {'OPENAI_API_KEY': 'fixture-key'})
    @patch.object(ai_import, 'request_json')
    def test_structured_response_and_unknown_values(self, upstream):
        upstream.return_value = {
            'status': 'completed',
            'output': [{'type': 'message', 'content': [{
                'type': 'output_text',
                'text': json.dumps({'ambiguous': False, 'title': 'Куртка', 'available': None,
                                    'material': None, 'purchase_price': '200 USD'}),
            }]}],
        }
        x, usage = ai_import.analyze_images([b'first', b'second'])
        self.assertIsNone(usage)
        self.assertEqual(x['title'], 'Куртка')
        for unknown in ('available', 'material', 'purchase_price', 'supplier_name'):
            self.assertEqual(x[unknown], '')
        request = json.loads(upstream.call_args.args[3])
        self.assertFalse(request['store'])
        self.assertTrue(request['text']['format']['strict'])
        self.assertEqual(len(request['input'][0]['content']), 3)
        self.assertNotIn('fixture-key', json.dumps(request))

    @patch.dict('os.environ', {'OPENAI_API_KEY': 'fixture-key'})
    @patch.object(ai_import, 'request_json')
    def test_ambiguous_product_is_rejected(self, upstream):
        upstream.return_value = {
            'status': 'completed',
            'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': '{"ambiguous": true}'}]}],
        }
        with self.assertRaisesRegex(ai_import.ImportErrorMessage, 'кілька'):
            ai_import.analyze_images([b'one'])

    @patch.dict('os.environ', {'SUPABASE_URL': 'https://untrusted.example', 'SUPABASE_STORAGE_KEY': 'fixture-key'})
    def test_storage_rejects_non_supabase_host(self):
        with self.assertRaises(ai_import.ImportErrorMessage):
            ai_import.storage_settings()



class UsageSettingsTests(unittest.TestCase):
    def test_screenshot_identity_ignores_order_and_duplicate_files(self):
        one = ai_usage.screenshot_batch([b'first', b'second'])
        self.assertEqual(one, ai_usage.screenshot_batch([b'second', b'first', b'first']))
        self.assertNotEqual(one, ai_usage.screenshot_batch([b'first']))

    @patch.dict('os.environ', {'AI_DAILY_LIMIT': '0'})
    def test_zero_disables_new_calls(self):
        self.assertEqual(ai_usage.daily_limit(), 0)

    @patch.dict('os.environ', {'AI_DAILY_LIMIT': '-1'})
    def test_negative_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            ai_usage.daily_limit()


if __name__ == '__main__':
    unittest.main()
