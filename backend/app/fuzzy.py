"""Outils de recherche tolérante : normalisation, mots vides, score de ressemblance."""
import re
import unicodedata
from difflib import SequenceMatcher

from .models import Book

STOPWORDS = {
    # français
    "le", "la", "les", "l", "un", "une", "des", "de", "du", "d", "et", "en", "au", "aux",
    "a", "à", "ou", "sur", "pour", "par", "dans", "avec",
    # anglais
    "the", "an", "of", "and", "in", "on", "to", "for",
}


def fold(value: str) -> str:
    """Minuscules, sans accents."""
    value = unicodedata.normalize("NFKD", value.lower())
    return "".join(c for c in value if not unicodedata.combining(c))


def words(value: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", fold(value))


def significant(value: str) -> list[str]:
    """Mots porteurs de sens (sans mots vides) ; tous les mots si la requête n'a que ça."""
    ws = words(value)
    return [w for w in ws if w not in STOPWORDS] or ws


def stem(word: str) -> str:
    """Racine grossière : ignore pluriel et féminin (évadées → evade)."""
    word = re.sub(r"([sx])\1+$", r"\1", word)  # s/x final doublé (evadess)
    if len(word) > 3 and word[-1] in "sx":
        word = word[:-1]
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return word


def prefix(word: str) -> str:
    """Préfixe pour une recherche par troncature : évadées → evadee (pluriel ôté)."""
    if len(word) >= 6 and word[-1] in "sx":
        return word[:-1]
    return word


def _matches(word: str, candidates: set[str]) -> float:
    """1 si le mot est présent, sinon ressemblance (≥ 0.75) avec le plus proche."""
    if word in candidates:
        return 1.0
    best = max((SequenceMatcher(None, word, c).ratio() for c in candidates), default=0)
    return best if best >= 0.75 else 0.0  # fautes de frappe légères


def main_title(title: str) -> str:
    """« Les Evadées. partie 1 » → « Les Evadées » ; « X : roman » → « X »."""
    return re.split(r"\s*(?:\. |:|;| / )\s*", title, maxsplit=1)[0]


def score(book: Book, query: str) -> float:
    """Ressemblance entre la requête et le livre (≈ 0 → 1,1) :
    - 75 % : part des mots de la requête trouvés dans titre / sous-titre / auteurs ;
    - 25 % : part du titre principal expliquée par la requête (favorise les titres exacts) ;
    - bonus 10 % : part de tous les mots tapés, articles compris (« Les »), présents
      dans le titre principal."""
    q = {stem(w) for w in significant(query)}
    if not q:
        return 0.0
    text = " ".join([book.title, book.subtitle or "", *book.authors])
    target = {stem(w) for w in words(text)}
    query_cov = sum(_matches(w, target) for w in q) / len(q)
    title_words = [stem(w) for w in significant(main_title(book.title))]
    title_cov = sum(_matches(w, q) for w in title_words) / len(title_words) if title_words else 0
    all_title = {stem(w) for w in words(main_title(book.title))}
    typed = [stem(w) for w in words(query)]
    exact = sum(w in all_title for w in typed) / len(typed)
    return 0.75 * query_cov + 0.25 * title_cov + 0.1 * exact


def _year(book: Book) -> int:
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", book.published_date or "")
    return int(m.group(1)) if m else 0


def rerank(books: list[Book], query: str) -> list[Book]:
    """Trie par ressemblance avec la requête, puis du plus récent au plus ancien ;
    l'ordre des sources départage les égalités restantes."""
    return sorted(books, key=lambda b: (-round(score(b, query), 2), -_year(b)))
