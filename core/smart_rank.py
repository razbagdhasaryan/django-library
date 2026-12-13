"""Local content model: TF-IDF cosine + latent semantic analysis, no network or PII."""
from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata
from threading import Lock

import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize

# Small explicit cross-language concept vocabulary. Extend with domain-reviewed terms.
CONCEPTS = {
    'space': {'space', 'cosmos', 'astronomy', 'planet', 'planets', 'космос', 'астрономия', 'планета', 'տիեզերք'},
    'computing': {'programming', 'coding', 'software', 'computer', 'python', 'программирование', 'код', 'ծրագրավորում'},
    'detective': {'detective', 'mystery', 'crime', 'investigation', 'детектив', 'расследование', 'հետաքննություն'},
    'history': {'history', 'historical', 'ancient', 'past', 'история', 'исторический', 'պատմություն'},
    'love': {'romance', 'love', 'relationship', 'любовь', 'романтика', 'սեր'},
    'finance': {'money', 'finance', 'investment', 'economics', 'финансы', 'деньги', 'տնտեսություն'},
    'psychology': {'psychology', 'mind', 'mental', 'behavior', 'психология', 'поведение', 'հոգեբանություն'},
    'magic': {'magic', 'fantasy', 'wizard', 'магия', 'фэнтези', 'կախարդանք'},
}
LOOKUP = {word: concept for concept, words in CONCEPTS.items() for word in words}
STOP = {'a', 'an', 'and', 'the', 'of', 'to', 'in', 'is', 'about', 'for', 'with', 'on', 'и', 'в', 'о', 'на', 'для', 'որ', 'և'}


def tokens(text):
    words = re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', str(text)).casefold())
    result = [word for word in words if len(word) > 1 and word not in STOP]
    return result + ['concept_' + LOOKUP[word] for word in result if word in LOOKUP]


@dataclass(frozen=True)
class Document:
    id: int
    title: str
    author: str
    genre: str
    description: str

    def text(self):
        return ' '.join([self.title, self.title, self.author, self.genre, self.description[:2400]])


class ContentIndex:
    def __init__(self, documents):
        self.documents = documents
        self.positions = {doc.id: i for i, doc in enumerate(documents)}
        self.vectorizer = None
        self.reducer = None
        self.matrix = None
        self.latent = None
        if not documents:
            return
        vectorizer = TfidfVectorizer(analyzer=tokens, max_features=20000, sublinear_tf=True, dtype=np.float32)
        try:
            matrix = vectorizer.fit_transform(doc.text() for doc in documents)
        except ValueError:  # All catalogue entries are empty or stopwords.
            return
        self.vectorizer, self.matrix = vectorizer, matrix
        dimensions = min(64, matrix.shape[0] - 1, matrix.shape[1] - 1)
        if dimensions >= 2:
            reducer = TruncatedSVD(n_components=dimensions, random_state=42)
            self.latent = normalize(reducer.fit_transform(matrix))
            self.reducer = reducer

    def _scores(self, vector):
        if self.matrix is None or vector.nnz == 0:
            return None
        lexical = (self.matrix @ normalize(vector).T).toarray().ravel()
        if self.reducer is None:
            return lexical
        latent = normalize(self.reducer.transform(vector))[0]
        return 0.8 * lexical + 0.2 * np.clip(self.latent @ latent, 0, 1)

    def _rank(self, scores, excluded=(), limit=12):
        if scores is None:
            return []
        excluded = set(excluded)
        rows = [(doc.id, float(score)) for doc, score in zip(self.documents, scores)
                if doc.id not in excluded and score >= 0.035]
        return sorted(rows, key=lambda pair: (-pair[1], pair[0]))[:limit]

    def search(self, query, limit=12):
        if self.vectorizer is None or not query.strip():
            return []
        return self._rank(self._scores(self.vectorizer.transform([query[:300]])), limit=limit)

    def recommend(self, liked_ids, excluded=(), limit=12):
        if self.matrix is None:
            return []
        positions = [self.positions[pk] for pk in dict.fromkeys(liked_ids) if pk in self.positions]
        if not positions:
            return []
        from scipy.sparse import csr_matrix
        centroid = csr_matrix(self.matrix[positions].mean(axis=0))
        return self._rank(self._scores(centroid), set(excluded) | set(liked_ids), limit)


@lru_cache(maxsize=2)
def _cached_index(documents):
    return ContentIndex(documents)


_build_lock = Lock()


def content_index(documents):
    # Avoid simultaneous cold model fits within a worker. No personal data is cached.
    with _build_lock:
        return _cached_index(documents)
