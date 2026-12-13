"""Pure ML tests runnable without Django, database, keys or network."""
import unittest
from core.smart_rank import Document, content_index, tokens


class ContentModelTests(unittest.TestCase):
    def setUp(self):
        self.docs = (
            Document(1, 'Cosmos', 'Sagan', 'Science', 'Astronomy stars galaxies and space'),
            Document(2, 'Planet stories', 'Writer', 'Science', 'Planets astronomy solar system'),
            Document(3, 'Baking', 'Cook', 'Non-Fiction', 'Bread recipes kitchen'),
            Document(4, 'Python programming', 'Coder', 'Science', 'Software computer coding'),
            Document(5, 'Detective tales', 'Writer', 'Mystery', 'Crime investigation detective'),
        )
        self.index = content_index(self.docs)

    def test_concept_expansion(self):
        self.assertIn('concept_space', tokens('КОСМОС'))
        self.assertIn('concept_space', tokens('տիեզերք'))

    def test_semantic_cross_language(self):
        result = self.index.search('космос')
        self.assertEqual({pk for pk, _ in result[:2]}, {1, 2})
        self.assertNotIn(3, [pk for pk, _ in result])

    def test_description_search(self):
        self.assertEqual(self.index.search('bread')[0][0], 3)

    def test_out_of_vocabulary(self):
        self.assertEqual(self.index.search('zzzzqqq'), [])

    def test_blank_query(self):
        self.assertEqual(self.index.search('  '), [])

    def test_personalization(self):
        result = self.index.recommend([1])
        self.assertEqual(result[0][0], 2)
        self.assertNotIn(1, [pk for pk, _ in result])

    def test_exclusion(self):
        self.assertNotIn(2, [pk for pk, _ in self.index.recommend([1], excluded=[2])])

    def test_no_history(self):
        self.assertEqual(self.index.recommend([]), [])
        self.assertEqual(self.index.recommend([999]), [])

    def test_empty_catalogue(self):
        empty = content_index(())
        self.assertEqual(empty.search('space'), [])
        self.assertEqual(empty.recommend([1]), [])

    def test_single_book(self):
        model = content_index(self.docs[:1])
        self.assertEqual(model.search('space')[0][0], 1)
        self.assertEqual(model.recommend([1]), [])

    def test_limit_and_determinism(self):
        self.assertEqual(len(self.index.search('space', limit=1)), 1)
        self.assertEqual(self.index.search('space'), self.index.search('space'))

    def test_cache_reuse(self):
        self.assertIs(self.index, content_index(self.docs))

    def test_no_words_corpus(self):
        model = content_index((Document(1, 'a', '', '', 'the'),))
        self.assertEqual(model.search('space'), [])
