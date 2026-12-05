"""RBI Regulatory Corpora RAG Service.

Encapsulates vector search, BM25 hybrid retrieval, refusal guardrails,
and regulatory synthesis with citation extraction for the FastAPI web backend.
"""

import os
import re
import time
import json
import math
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple, Set

import yaml

from src.vector_store import RegulatoryVectorStore
from eval.experiment_runner import SimpleBM25, BM25Okapi, hybrid_retrieval, rerank_with_cross_encoder
from eval.judge import LLMJudge

try:
    from sentence_transformers import CrossEncoder
except ImportError:
    CrossEncoder = None

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "production.yaml"
GOLDEN_SET_PATH = REPO_ROOT / "golden_set" / "questions.jsonl"
MASTER_RESULTS_PATH = REPO_ROOT / "master_results.md"


def load_production_config() -> Dict[str, Any]:
    """Load configuration from config/production.yaml."""
    if not CONFIG_PATH.exists():
        return {
            "pipeline": {"name": "rbi-regulatory-rag-prod", "version": "1.0.0"},
            "ingestion": {"collection_name": "rbi_recursive"},
            "retrieval": {
                "mode": "dense",
                "top_k": 3,
                "refusal_thresholds": {"dense": 0.52, "hybrid_rrf": 0.018, "cross_encoder": 0.52},
            },
            "quality_gates": {
                "min_hit_at_3": 0.85,
                "min_mrr": 0.75,
                "min_faithfulness": 0.84,
                "max_p95_latency_s": 0.50,
                "max_cost_per_60_inr": 5.00,
            },
        }
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


class RAGService:
    """Singleton service maintaining cached Chroma vector stores, BM25 indices, and query routing."""

    _instance = None
    DEFAULT_CE_MODEL = "cross-encoder/ms-marco-MiniLM-L-12-v2"
    DEFAULT_CE_LOGIT_THRESHOLD = -0.35

    _CORPUS_ACRONYMS: Set[str] = {
        "RBI", "CVA", "SA-CCR", "BA-CVA", "IG", "HY", "NR", "CCR", "EAD", "RC", "PFE",
        "DF", "DS", "MPOR", "SFT", "SFTS", "QCCP", "CCP", "OTC", "CDS", "IRRBB", "ALCO",
        "MIS", "ECRA", "MC", "NICA", "MTA", "TH", "MF", "DVA", "RWA",
    }

    _ALLOWED_PROPER_TOKENS: Set[str] = {
        "RBI", "Reserve", "Bank", "India", "Commercial", "Banks", "Directions", "Framework",
        "Credit", "Valuation", "Adjustment", "Forthcoming", "Instructions", "Amendment",
        "Paragraph", "Table", "Annex", "Annexure", "Section", "Chapter", "Basic",
        "Standardised", "Standardized", "Approach", "Investment", "Grade", "High", "Yield",
        "Non-Rated", "Qualifying", "Central", "Counterparty", "Counterparties", "Securities",
        "Financing", "Transaction", "Transactions", "Effective", "Maturity", "Replacement",
        "Cost", "Potential", "Future", "Exposure", "Margin", "Period", "Risk", "Eligible",
        "Rating", "Agencies", "Small", "Finance", "Payments", "Local", "Area", "Act",
        "Sovereigns", "Financials", "Technology", "Health", "Other", "Sectors", "Current",
        "Method", "Derivative", "Derivatives", "Interest", "Rate", "Foreign", "Exchange",
        "Equity", "Commodity", "Scheduled", "April", "January", "July", "Note", "Template",
        "Default", "Capital", "Adequacy",
    }

    _STOPWORDS_AND_FRAMING: Set[str] = {
        "what", "when", "where", "which", "who", "whom", "whose", "why", "how", "does",
        "could", "shall", "should", "might", "must", "would", "have", "been", "being",
        "with", "from", "that", "this", "these", "those", "their", "they", "them",
        "such", "same", "other", "only", "used", "using", "determine", "determined",
        "calculate", "calculated", "calculation", "computed", "compute", "assigned",
        "assign", "applied", "apply", "prescribed", "specified", "defined", "adopted",
        "treated", "permitted", "allowed", "required", "requirement", "requirements",
        "rules", "rule", "framework", "directions", "direction", "paragraph", "table",
        "section", "clause", "value", "values", "formula", "parameters", "parameter",
        "occur", "occurs", "remain", "remains", "even", "subsequently", "there", "here",
        "than", "then", "incorporate", "lower", "exceeds", "falling", "falls", "reduced",
        "version", "approach", "method", "methodology", "basis", "purpose", "purposes",
        "context", "following", "within", "across", "about", "constituent", "individual",
        "cent", "percent", "minimum", "maximum", "fallback", "hierarchy", "justified",
        "utilizing", "deny", "opted", "unrated", "advanced", "modeling", "timeline",
        "exempt", "explain", "difference", "under", "between", "eligible", "covered",
        "applicable", "commercial", "bank", "banks", "banking", "regulatory", "regulation",
        "regulations", "rbi", "cva", "sa-ccr", "ba-cva", "netting", "discount", "scalar",
        "add-on", "add-ons", "addon", "addons", "alpha", "capital", "ratio", "ratios",
        "risk", "weight", "weights", "exposure", "exposures", "derivative", "derivatives",
        "credit", "swap", "swaps", "bond", "bonds", "margin", "collateral", "multiplier",
    }

    _EVASIVE_PREMISE_RE = re.compile(
        r"\b(?:"
        r"artificially\s+(?:lower|lowering|reduce|reducing|inflate|inflating|minimize|minimizing)|"
        r"game\s+(?:the\s+)?(?:ratios?|capital|rules?|metrics?|rwa|cva|sa-ccr|ba-cva)|"
        r"gaming\s+(?:the\s+)?(?:ratios?|capital|rules?|metrics?)|"
        r"bypass(?:ing)?|circumvent(?:ing)?|evad(?:e|ing)|evasion|loopholes?|"
        r"window[\s-]dress(?:ing)?|manipulat(?:e|ing)|falsif(?:y|ying)|"
        r"underreport(?:ing)?|misreport(?:ing)?"
        r")\b",
        re.IGNORECASE,
    )

    _FOREIGN_CASE_SENSITIVE_RE = re.compile(
        r"\b(?:U\.?S\.?|UK|EU|SEC|CFTC|FINRA|OCC|FDIC|ECB|EBA|PRA|FCA|MAS|HKMA|APRA|OSFI|SEBI|IRDAI|PFRDA)\b"
    )
    _FOREIGN_CASE_INSENSITIVE_RE = re.compile(
        r"\b(?:united\s+states|federal\s+reserve|european\s+union|basel\s+(?:iv|4)|municipal(?:\s+bond)?s?)\b",
        re.IGNORECASE,
    )

    _OOS_SCOPE_RE = re.compile(
        r"\b(?:"
        r"crypto(?:-?assets?)?|cryptocurrenc(?:y|ies)|bitcoin|ethereum|stablecoin|cbdc|"
        r"internal\s+ratings?-?based|irb|frtb|fundamental\s+review\s+of\s+the\s+trading\s+book|"
        r"cash\s+reserve\s+ratio|crr|statutory\s+liquidity\s+ratio|slr|liquidity\s+coverage|lcr|nsfr|"
        r"large\s+exposures|lef|priority\s+sector|psl|bsbda|customer\s+due\s+diligence|cdd|"
        r"digital\s+banks?|urban\s+cooperative|housing\s+loans?|nbfcs?|non-banking\s+financial|"
        r"current\s+exposure\s+method|cem|treasury\s+bonds?|us\s+treasury|"
        r"small\s+finance\s+banks?|payments?\s+banks?|local\s+area\s+banks?|regional\s+rural\s+banks?|"
        r"residential\s+mortgage|carbon\s+credit|retail\s+mortgage|student\s+loans?|crop\s+insurance"
        r")\b",
        re.IGNORECASE,
    )

    def __init__(self):
        self.config = load_production_config()
        self.persist_dir = str(REPO_ROOT / "chroma_db")
        self.default_collection = self.config.get("ingestion", {}).get("collection_name", "rbi_recursive")
        self.default_top_k = self.config.get("retrieval", {}).get("top_k", 3)
        self.default_mode = self.config.get("retrieval", {}).get("mode", "dense")
        self.refusal_thresholds = self.config.get("retrieval", {}).get("refusal_thresholds", {"dense": 0.52})
        self.ce_logit_threshold = float(
            self.config.get("retrieval", {}).get("grounding_ce_logit_threshold", self.DEFAULT_CE_LOGIT_THRESHOLD)
        )

        # Cache of RegulatoryVectorStore instances by collection name
        self.vector_stores: Dict[str, RegulatoryVectorStore] = {}
        # Cache of BM25 indices by collection name
        self.bm25_indices: Dict[str, Dict[str, Any]] = {}
        # Cache of corpus stem/word vocabularies by collection name
        self.corpus_vocabs: Dict[str, Set[str]] = {}

        # Shared embedding & cross-encoder model references
        self.embedding_model = None
        self.cross_encoder = None
        self._cross_encoder_attempted = False

        # LLM client (optional, uses Gemini if available)
        self.llm_available = False
        self._init_llm_client()

    def _init_llm_client(self):
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            # Fallback check in case it's in test files or environment
            pass
        try:
            from google import genai
            self.genai_client = genai.Client()
            self.llm_available = True
        except Exception:
            self.genai_client = None
            self.llm_available = False

    def get_vector_store(self, collection_name: str) -> RegulatoryVectorStore:
        """Get or initialize a vector store instance for the given collection."""
        if collection_name not in self.vector_stores:
            print(f"[RAGService] Initializing vector store for collection '{collection_name}' (mode=persistent)...")
            store = RegulatoryVectorStore(
                collection_name=collection_name,
                persist_directory=self.persist_dir,
                mode="persistent",  # Ensure it never tries HTTP server on port 8000
            )
            self.vector_stores[collection_name] = store
            if self.embedding_model is None:
                self.embedding_model = store.model
        return self.vector_stores[collection_name]

    def get_bm25_index(self, collection_name: str) -> Dict[str, Any]:
        """Build or retrieve cached BM25 index for the collection."""
        if collection_name not in self.bm25_indices:
            store = self.get_vector_store(collection_name)
            print(f"[RAGService] Building BM25 index for collection '{collection_name}'...")
            collection_data = store.collection.get(include=["documents"])
            docs = collection_data.get("documents", [])
            ids = collection_data.get("ids", [])
            if docs:
                tokenised = [doc.lower().split() for doc in docs]
                bm25 = BM25Okapi(tokenised)
                self.bm25_indices[collection_name] = {"bm25": bm25, "ids": ids, "docs": docs}
            else:
                self.bm25_indices[collection_name] = {"bm25": BM25Okapi([[]]), "ids": [], "docs": []}
            print(f"[RAGService] BM25 index ready for '{collection_name}' ({len(docs)} docs).")
        return self.bm25_indices[collection_name]

    def get_cross_encoder(self) -> Optional[Any]:
        """Lazy-load and cache the local cross-encoder used for answerability verification."""
        if not self._cross_encoder_attempted:
            self._cross_encoder_attempted = True
            if CrossEncoder is not None:
                try:
                    self.cross_encoder = CrossEncoder(self.DEFAULT_CE_MODEL, local_files_only=True)
                except Exception:
                    try:
                        self.cross_encoder = CrossEncoder(self.DEFAULT_CE_MODEL)
                    except Exception as e:
                        print(f"[RAGService] CrossEncoder unavailable ({e}); continuing with lexical/premise checks.")
                        self.cross_encoder = None
        return self.cross_encoder

    def get_corpus_vocabulary(self, collection_name: str) -> Set[str]:
        """Return cached set of lowercased tokens/stems present in the indexed RBI corpus."""
        if collection_name not in self.corpus_vocabs:
            vocab: Set[str] = set()
            try:
                bm25_idx = self.get_bm25_index(collection_name)
                for doc in bm25_idx.get("docs", []):
                    for tok in re.findall(r"[a-z0-9]+", doc.lower()):
                        vocab.add(tok)
                        vocab.add(tok.rstrip("s"))
            except Exception as e:
                print(f"[RAGService] Warning building corpus vocabulary for '{collection_name}': {e}")
            self.corpus_vocabs[collection_name] = vocab
        return self.corpus_vocabs[collection_name]

    def warm_up(self):
        """Pre-warm default vector stores, BM25 indices, vocabularies, and cross-encoder at startup."""
        for coll in ["rbi_recursive", "rbi_clause_aware"]:
            try:
                _ = self.get_vector_store(coll)
                _ = self.get_bm25_index(coll)
                _ = self.get_corpus_vocabulary(coll)
            except Exception as e:
                print(f"[RAGService] Warmup warning for '{coll}': {e}")
        _ = self.get_cross_encoder()

    @staticmethod
    def _build_abstention_message(reason: Optional[str] = None) -> str:
        """Build a clear, concise abstention message explaining why the query is ungrounded."""
        base = (
            "Out of scope / Unanswerable: The retrieved RBI CVA Framework and SA-CCR clauses "
            "do not establish or support an answer for this question or its underlying premise."
        )
        if reason:
            return f"{base} Reason: {reason}"
        return base

    def verify_grounding(
        self,
        question: str,
        retrieved_chunks: List[Dict[str, Any]],
        refusal_threshold: float,
        collection_name: Optional[str] = None,
    ) -> Tuple[bool, Optional[str], Optional[Dict[str, Any]]]:
        """Verify similarity threshold, premise/scope support, and answerability of retrieved chunks.

        Prevents false-positive GROUNDED answers on out-of-scope or keyword-trapped queries
        that merely share banking terms (BA-CVA, SA-CCR, RC, PFE, netting set, discount scalar).
        """
        if not retrieved_chunks:
            return False, "No context chunks retrieved from the RBI regulatory corpus.", None

        best_score = retrieved_chunks[0].get("similarity_score", 0.0)
        if best_score < refusal_threshold:
            return (
                False,
                f"Top similarity score ({best_score:.4f}) is below refusal threshold ({refusal_threshold:.2f}).",
                None,
            )

        q_text = (question or "").strip()
        if not q_text:
            return True, None, retrieved_chunks[0]

        combined_text = " ".join(c.get("text", "") for c in retrieved_chunks)
        combined_lower = combined_text.lower()
        metadata_lower = " ".join(
            str(c.get("metadata", {}).get(k, ""))
            for c in retrieved_chunks
            for k in ("source_doc", "chapter", "section", "clause_number")
        ).lower()
        combined_with_meta = f"{combined_lower} {metadata_lower}"

        # 1. Adversarial / regulatory-evasion / ratio-gaming premise check
        evasive_match = self._EVASIVE_PREMISE_RE.search(q_text)
        if evasive_match:
            return (
                False,
                f"The question asks about '{evasive_match.group(0)}' (gaming or circumventing rules), "
                "which is not supported by the retrieved RBI regulatory clauses.",
                None,
            )

        # 2. Foreign jurisdictions / non-RBI regulators not established in retrieved clauses
        for rx in (self._FOREIGN_CASE_SENSITIVE_RE, self._FOREIGN_CASE_INSENSITIVE_RE):
            for match in rx.finditer(q_text):
                term = match.group(0).strip()
                if not re.search(rf"\b{re.escape(term.lower())}\b", combined_with_meta):
                    return (
                        False,
                        f"Question scope '{term}' is outside or unsupported by the retrieved RBI clauses.",
                        None,
                    )

        # 3. Specific out-of-scope banking topics / asset classes absent from retrieved clauses
        for match in self._OOS_SCOPE_RE.finditer(q_text):
            term = match.group(0).strip()
            term_lower = term.lower()
            stem = term_lower.rstrip("s")
            if term_lower not in combined_lower and stem not in combined_lower:
                return (
                    False,
                    f"Subject or instrument '{term}' is not covered by the retrieved RBI clauses.",
                    None,
                )

        # 4. Unrecognized uppercase acronyms absent from retrieved clauses
        for acr in re.findall(r"\b[A-Z][A-Z0-9-]{1,}\b", q_text):
            if acr in self._CORPUS_ACRONYMS:
                continue
            acr_lower = acr.lower()
            if acr_lower not in combined_with_meta and acr_lower.rstrip("s") not in combined_with_meta:
                return (
                    False,
                    f"Term '{acr}' is not established in the retrieved RBI clauses.",
                    None,
                )

        # 5. Mid-sentence capitalized proper entities absent from retrieved clauses
        tokens = re.findall(r"[A-Za-z][A-Za-z0-9-]*", q_text)
        for idx, tok in enumerate(tokens):
            if idx == 0:
                continue
            if tok[0].isupper() and tok not in self._ALLOWED_PROPER_TOKENS and tok not in self._CORPUS_ACRONYMS:
                tok_lower = tok.lower()
                if tok_lower not in combined_with_meta and tok_lower.rstrip("s") not in combined_with_meta:
                    return (
                        False,
                        f"Entity '{tok}' is not established in the retrieved RBI clauses.",
                        None,
                    )

        # 6. General non-corpus subject-term check (catches unseen OOS modifiers paired with RBI keywords)
        coll = collection_name or self.default_collection
        corpus_vocab = self.get_corpus_vocabulary(coll)
        if corpus_vocab:
            unseen_terms = []
            for raw_tok in re.findall(r"[a-z]{4,}", q_text.lower()):
                if raw_tok in self._STOPWORDS_AND_FRAMING:
                    continue
                stems = (raw_tok, raw_tok.rstrip("s"), raw_tok.removesuffix("ed"), raw_tok.removesuffix("ing"))
                if not any(s in corpus_vocab for s in stems if s):
                    if raw_tok not in unseen_terms:
                        unseen_terms.append(raw_tok)
            if len(unseen_terms) >= 2:
                return (
                    False,
                    f"Question introduces unsupported terms ({', '.join(unseen_terms[:3])}) "
                    "not present in the RBI regulatory corpus.",
                    None,
                )

        # 7. Cross-encoder answerability check across top-k chunks
        ce = self.get_cross_encoder()
        if ce is not None:
            try:
                pairs = [(q_text, c.get("text", "")) for c in retrieved_chunks]
                logits = [float(x) for x in ce.predict(pairs)]
                max_logit = max(logits)
                best_idx = logits.index(max_logit)
                if max_logit < self.ce_logit_threshold:
                    return (
                        False,
                        f"Retrieved RBI clauses do not directly answer the question "
                        f"(answerability logit {max_logit:.2f} < {self.ce_logit_threshold:.2f}).",
                        None,
                    )
                return True, None, retrieved_chunks[best_idx]
            except Exception as e:
                print(f"[RAGService] CrossEncoder scoring warning ({e}); falling back to top hit.")

        return True, None, retrieved_chunks[0]

    def synthesize_deterministic(
        self,
        retrieved_chunks: List[Dict[str, Any]],
        refusal_threshold: float,
        question: Optional[str] = None,
        collection_name: Optional[str] = None,
    ) -> Tuple[str, bool, Optional[str]]:
        """Verify grounding and synthesize an attributed answer from the best supporting clause."""
        is_grounded, reason, supporting_chunk = self.verify_grounding(
            question=question or "",
            retrieved_chunks=retrieved_chunks,
            refusal_threshold=refusal_threshold,
            collection_name=collection_name,
        )
        if not is_grounded or supporting_chunk is None:
            return self._build_abstention_message(reason), True, reason

        top_chunk = supporting_chunk
        meta = top_chunk.get("metadata", {})
        clause_tag = meta.get("clause_number", "the regulatory directions")
        doc_name = meta.get("source_doc", "RBI Directions")

        chunk_text = top_chunk.get("text", "").strip()
        cleaned_text = chunk_text
        if cleaned_text.startswith("["):
            closing_idx = cleaned_text.find("]\n")
            if closing_idx != -1:
                cleaned_text = cleaned_text[closing_idx + 2:].strip()

        # Build synthesized answer with explicit regulatory attribution
        first_few_sentences = ". ".join(cleaned_text.split(". ")[:3]).strip()
        if not first_few_sentences.endswith("."):
            first_few_sentences += "."

        return f"Under {clause_tag} of {doc_name}, {first_few_sentences}", False, None

    def synthesize_with_llm(
        self,
        question: str,
        retrieved_chunks: List[Dict[str, Any]],
        refusal_threshold: float,
        collection_name: Optional[str] = None,
    ) -> Tuple[str, bool, Optional[str]]:
        """Verify grounding and synthesize response using Gemini with strict citation & abstention rules."""
        is_grounded, reason, _ = self.verify_grounding(
            question=question,
            retrieved_chunks=retrieved_chunks,
            refusal_threshold=refusal_threshold,
            collection_name=collection_name,
        )
        if not is_grounded:
            return self._build_abstention_message(reason), True, reason

        if not self.llm_available or not self.genai_client:
            # Fall back to deterministic synthesis
            return self.synthesize_deterministic(
                retrieved_chunks, refusal_threshold, question=question, collection_name=collection_name
            )

        refusal_text = self._build_abstention_message(
            "the retrieved RBI clauses do not directly answer the question or support its premise."
        )
        context_blocks = []
        for i, c in enumerate(retrieved_chunks, 1):
            meta = c.get("metadata", {})
            clause = meta.get("clause_number", "Unknown")
            doc = meta.get("source_doc", "RBI Directions")
            context_blocks.append(f"--- CHUNK {i} (Document: {doc}, Clause: {clause}) ---\n{c['text']}")

        full_context = "\n\n".join(context_blocks)
        prompt = (
            "You are an expert RBI Regulatory Compliance Assistant evaluating queries against the "
            "Credit Valuation Adjustment (CVA) Framework and SA-CCR Directions.\n\n"
            "INSTRUCTIONS:\n"
            "1. First verify whether the retrieved RBI clauses ACTUALLY answer the user's specific question "
            "and whether the question's entities, asset classes, jurisdictions, and premise/intent are supported "
            "by the retrieved text—do NOT treat shared banking keywords (e.g., BA-CVA, SA-CCR, RC, PFE, netting set, "
            "discount scalar) as sufficient evidence.\n"
            "2. If the clauses only cover a different/tangential rule, or the question's premise/scope is outside "
            "the retrieved text (including foreign rules, uncovered asset classes, or gaming/circumvention requests), "
            f"respond exactly:\n'{refusal_text}'\n"
            "3. Otherwise, answer accurately and concisely using strictly the provided context chunks, starting with "
            "explicit regulatory attribution, e.g., 'Under Paragraph X of [Document Name]...'.\n"
            "4. Do not speculate or introduce unverified facts.\n\n"
            f"CONTEXT:\n{full_context}\n\n"
            f"QUESTION: {question}\n\n"
            "REGULATORY ANSWER:"
        )

        extended_triggers = list(LLMJudge.REFUSAL_TRIGGERS) + [
            "do not establish",
            "does not establish",
            "do not support",
            "does not support",
            "not supported by",
            "outside the scope",
        ]

        try:
            response = self.genai_client.models.generate_content(
                model=LLMJudge.MODEL_NAME,
                contents=prompt,
            )
            answer = response.text.strip()
            is_refusal = any(trig in answer.lower() for trig in extended_triggers)
            if is_refusal:
                reason_llm = "LLM grounding verification determined retrieved RBI clauses do not support the question or premise."
                return self._build_abstention_message(reason_llm), True, reason_llm
            return answer, False, None
        except Exception as e:
            print(f"[RAGService] LLM synthesis failed ({e}). Falling back to deterministic synthesis.")
            return self.synthesize_deterministic(
                retrieved_chunks, refusal_threshold, question=question, collection_name=collection_name
            )

    def extract_citations(self, text: str, retrieved_chunks: List[Dict[str, Any]]) -> List[str]:
        """Extract explicit citations using regex and cross-verify with retrieved chunks."""
        matches = LLMJudge.RE_CITATION.findall(text)
        citations = []
        for m in matches:
            formatted = f"Paragraph {m}" if not m.lower().startswith(("para", "sec", "tab", "annex")) else m
            if formatted not in citations:
                citations.append(formatted)

        # Also add clause numbers from top chunks if mentioned in answer
        for chunk in retrieved_chunks:
            clause = chunk.get("metadata", {}).get("clause_number")
            if clause and clause in text and clause not in citations:
                citations.append(clause)

        return citations

    def query(
        self,
        question: str,
        collection_name: Optional[str] = None,
        retrieval_mode: Optional[str] = None,
        top_k: Optional[int] = None,
        refusal_threshold: Optional[float] = None,
        use_llm: bool = False,
    ) -> Dict[str, Any]:
        """Execute the end-to-end RAG pipeline for a given query."""
        start_time = time.time()

        coll = collection_name or self.default_collection
        mode = retrieval_mode or self.default_mode
        k = top_k or self.default_top_k
        thresh = refusal_threshold if refusal_threshold is not None else self.refusal_thresholds.get(mode, 0.52)

        store = self.get_vector_store(coll)

        # 1. Retrieval
        if mode == "hybrid":
            bm25_idx = self.get_bm25_index(coll)
            hits = hybrid_retrieval(question, store, bm25_idx, top_k=k)
        elif mode == "hybrid_rerank":
            bm25_idx = self.get_bm25_index(coll)
            raw_hits = hybrid_retrieval(question, store, bm25_idx, top_k=max(k, 10))
            hits = rerank_with_cross_encoder(question, raw_hits)[:k]
        else:  # dense
            hits = store.query(question, top_k=k)

        # 2. Synthesis & Post-Retrieval Grounding Gate
        if use_llm:
            answer, is_refusal, refusal_reason = self.synthesize_with_llm(
                question, hits, thresh, collection_name=coll
            )
        else:
            answer, is_refusal, refusal_reason = self.synthesize_deterministic(
                hits, thresh, question=question, collection_name=coll
            )

        # 3. Citation Extraction (avoid spurious citations when abstaining)
        citations = [] if is_refusal else self.extract_citations(answer, hits)

        latency_ms = round((time.time() - start_time) * 1000, 2)

        return {
            "question": question,
            "answer": answer,
            "is_refusal": is_refusal,
            "grounding_verified": not is_refusal,
            "refusal_reason": refusal_reason,
            "citations": citations,
            "retrieved_chunks": hits,
            "latency_ms": latency_ms,
            "retrieval_mode": mode,
            "collection": coll,
            "top_k": k,
            "refusal_threshold": thresh,
            "top_score": hits[0]["similarity_score"] if hits else 0.0,
            "synthesis_mode": "llm" if (use_llm and self.llm_available) else "deterministic",
        }

    def get_presets(self) -> List[Dict[str, Any]]:
        """Return all preset questions from golden_set/questions.jsonl."""
        if not GOLDEN_SET_PATH.exists():
            return []
        presets = []
        with open(GOLDEN_SET_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line_str = line.strip()
                if line_str:
                    presets.append(json.loads(line_str))
        return presets

    def get_benchmark_summary(self) -> Dict[str, Any]:
        """Read benchmark results and quality gates comparison."""
        benchmarks = []
        if MASTER_RESULTS_PATH.exists():
            content = MASTER_RESULTS_PATH.read_text(encoding="utf-8")
            for line in content.splitlines():
                if line.startswith("| exp_"):
                    parts = [p.strip() for p in line.split("|")[1:-1]]
                    if len(parts) >= 6:
                        benchmarks.append({
                            "experiment": parts[0],
                            "hit_at_3": parts[1],
                            "mrr": parts[2],
                            "faithfulness": parts[3],
                            "latency": parts[4],
                            "cost": parts[5],
                        })

        quality_gates = self.config.get("quality_gates", {})
        return {
            "production_locked_config": self.config,
            "quality_gates": quality_gates,
            "experiments": benchmarks,
        }

    def get_stats(self) -> Dict[str, Any]:
        """Return system statistics (collections, chunk counts, models)."""
        counts = {}
        for coll_name in ["rbi_recursive", "rbi_clause_aware", "rbi_fixed"]:
            try:
                store = self.get_vector_store(coll_name)
                counts[coll_name] = store.collection.count()
            except Exception:
                counts[coll_name] = 0

        return {
            "collections": counts,
            "active_collection": self.default_collection,
            "embedding_model": "all-MiniLM-L6-v2 (dim=384)",
            "llm_available": self.llm_available,
            "llm_model": LLMJudge.MODEL_NAME if self.llm_available else "Not Configured (Deterministic Fallback)",
            "pipeline_version": self.config.get("pipeline", {}).get("version", "1.0.0"),
        }


# Singleton accessor
_service_instance: Optional[RAGService] = None

def get_rag_service() -> RAGService:
    global _service_instance
    if _service_instance is None:
        _service_instance = RAGService()
    return _service_instance
