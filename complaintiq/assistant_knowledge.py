"""Reviewed, attributed excerpts for the small offline RAG corpus."""

from dataclasses import dataclass

from sklearn.feature_extraction.text import TfidfVectorizer

from .assistant_types import Source


@dataclass(frozen=True)
class Chunk:
    document: str
    identifier: str
    title: str
    location: str
    text: str
    keywords: str

    def source(self) -> Source:
        return Source(document_id=self.document, chunk_id=self.identifier, title=self.title, location=self.location)


CORPUS = (
    Chunk("cfpb-database", "cfpb-representativeness", "CFPB Consumer Complaint Database",
          "https://www.consumerfinance.gov/data-research/consumer-complaints/",
          "The CFPB database reflects complaints eligible for publication. It is not a statistical sample of consumer experiences. "
          "Geographic counts depend in part on population size, and counts by company can reflect the size of its customer base.",
          "limitations interpretation bias representative population prevalence geographic rates complaints statistics"),
    Chunk("analytics", "analytics-metrics", "ComplaintIQ analytics metric dictionary", "docs/analytics.md#sql-files-and-metric-dictionary",
          "Timely response rate divides timely responses by timely plus untimely responses. Unknown statuses are counted separately. "
          "A timely response records timing only. Complaint counts do not establish verified misconduct or population-adjusted rates.",
          "limitations resolution resolved denominator timeliness unknown response meaning statistics"),
    Chunk("analytics", "analytics-snapshot", "ComplaintIQ snapshot coverage", "docs/analytics.md#sql-files-and-metric-dictionary",
          "This closed historical snapshot covers May through July of the documented snapshot year. "
          "Dates are receipt dates. Missing states and channels remain separate categories, and an absent date can indicate missing coverage.",
          "coverage date warehouse data quality missing state archive snapshot July May June source"),
    Chunk("model-benchmark", "model-reliability", "Frozen classifier held-out benchmark", "docs/final-ml-benchmark.md#july-results-and-deployment-choice",
          "The balanced logistic classifier was evaluated on a later chronological holdout. It performed comparably to the transformer "
          "within the reported uncertainty, with a smaller artifact and lower CPU latency. Some minority classes and the distinction between bank accounts and money transfers remain challenging.",
          "model classifier classification reliability reliable accuracy macro f1 performance logistic transformer results evaluation benchmark holdout"),
    Chunk("model-benchmark", "model-calibration", "Frozen classifier calibration and review", "docs/final-ml-benchmark.md#calibration-and-review-policy",
          "Calibration and the review threshold were set using June data, before July holdout evaluation. The review policy flags low-confidence cases. "
          "Calibration and review coverage can shift with production input, and labels reflect the consumer-selected product taxonomy.",
          "confidence reliability classifier classification calibration model human review threshold abstention limitation"),
)


class Knowledge:
    def __init__(self):
        self.vectorizer = TfidfVectorizer(ngram_range=(1, 2), stop_words="english", sublinear_tf=True)
        self.index = self.vectorizer.fit_transform([f"{chunk.title} {chunk.text} {chunk.keywords}" for chunk in CORPUS])

    def retrieve(self, question: str) -> list[tuple[Chunk, float]]:
        query = self.vectorizer.transform([question])
        scores = (self.index @ query.T).toarray().ravel()
        ranked = sorted(range(len(CORPUS)), key=lambda i: (-scores[i], CORPUS[i].identifier))
        return [(CORPUS[i], float(scores[i])) for i in ranked[:2] if scores[i] >= 0.09]
