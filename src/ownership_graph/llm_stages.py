"""Kaggle T4 에서 도는 LLM·임베딩 단계. 로컬에서는 돌리지 않는다(vLLM·torch 필요).

    python -m ownership_graph.llm_stages --in IN_DIR --out OUT_DIR extract:0/2 embed ...

단계
- extract:i/n  B. 청크 i::n 에서 지분 관계 추출 → extract_{i}.jsonl
- embed        C. 청크 임베딩(KURE-v1, CLS 풀링, L2 정규화) → corpus_emb.npy, corpus_ids.json
- phrase       질문 템플릿 → 자연어 문장 → phrased.jsonl (회사 이름이 그대로 남지 않으면 템플릿 유지)
- route        A·B. 질문 → 함수 호출 → route.jsonl
- cypher       D. 질문 → Cypher → Kùzu 실행, 오류면 한 번 고쳐서 재실행 → cypher.jsonl
- rag          C. 질문 임베딩 → 상위 k 청크 → 답 → rag.jsonl

모든 생성은 temperature 0. RAG 를 뺀 단계는 JSON 스키마로 출력 형식을 제한한다. 단계마다 걸린 시간과 토큰 수를 stage_stats.json 에 남긴다.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from ownership_graph import prompts as P
from ownership_graph.names import normalize

MODEL = os.environ.get("LLM_MODEL", "Qwen/Qwen3-4B-Instruct-2507")
MODEL_REV = os.environ.get("LLM_REVISION", "cdbee75f17c01a7cc42f958dc650907174af0554")
EMBED = os.environ.get("EMBED_MODEL", "nlpai-lab/KURE-v1")
EMBED_REV = os.environ.get("EMBED_REVISION", "8b418a58414668e75532ed045c22d9ca018ae2b2")
MAX_MODEL_LEN = int(os.environ.get("MAX_MODEL_LEN", "12288"))
RAG_TOP_K = int(os.environ.get("RAG_TOP_K", "6"))
BATCH = 256


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def append_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


class Runner:
    def __init__(self, in_dir: Path, out_dir: Path):
        self.in_dir, self.out = in_dir, out_dir
        self.out.mkdir(parents=True, exist_ok=True)
        self._llm = None
        # GPU 두 장에서 프로세스를 따로 돌리므로 통계 파일을 프로세스마다 나눈다
        self.stats_path = self.out / f"stage_stats_{os.environ.get('STATS_TAG', 'main')}.json"
        self.stats = json.loads(self.stats_path.read_text()) if self.stats_path.exists() else {}

    # ------------------------------------------------------------ 공통
    def llm(self):
        if self._llm is None:
            from vllm import LLM

            t = time.time()
            self._llm = LLM(
                model=MODEL,
                revision=MODEL_REV,
                dtype="float16",
                max_model_len=MAX_MODEL_LEN,
                gpu_memory_utilization=float(os.environ.get("GPU_UTIL", "0.80")),
                seed=0,
                # JSON 칸 사이 공백을 막는다. 허용하면 공백만 한도까지 내는 출력이 생긴다(k1 의 phrase 60건 중 9건)
                structured_outputs_config={"backend": "xgrammar", "disable_any_whitespace": True},
            )
            self._record("llm_load", time.time() - t, 0, 0, 0)
        return self._llm

    def _params(self, schema: dict | None, max_tokens: int):
        from vllm import SamplingParams

        if schema is None:
            return SamplingParams(temperature=0.0, max_tokens=max_tokens)
        try:
            from vllm.sampling_params import StructuredOutputsParams

            return SamplingParams(
                temperature=0.0,
                max_tokens=max_tokens,
                structured_outputs=StructuredOutputsParams(json=schema),
            )
        except ImportError:
            from vllm.sampling_params import GuidedDecodingParams

            return SamplingParams(
                temperature=0.0,
                max_tokens=max_tokens,
                guided_decoding=GuidedDecodingParams(json=schema),
            )

    def generate(self, convs: list[list[dict]], schema: dict | None, max_tokens: int) -> list[dict]:
        outs = self.llm().chat(convs, self._params(schema, max_tokens), use_tqdm=False)
        return [
            {
                "text": o.outputs[0].text,
                "prompt_tokens": len(o.prompt_token_ids),
                "completion_tokens": len(o.outputs[0].token_ids),
                "finish": o.outputs[0].finish_reason,
            }
            for o in outs
        ]

    def _record(self, stage: str, sec: float, n: int, ptok: int, ctok: int) -> None:
        s = self.stats.setdefault(
            stage, {"sec": 0.0, "items": 0, "prompt_tokens": 0, "completion_tokens": 0}
        )
        s["sec"] += sec
        s["items"] += n
        s["prompt_tokens"] += ptok
        s["completion_tokens"] += ctok
        self.stats_path.write_text(json.dumps(self.stats, ensure_ascii=False, indent=1))
        print(f"[stage] {stage} sec={sec:.1f} items={n} ptok={ptok} ctok={ctok}", flush=True)

    def _batched(
        self, stage: str, items: list[dict], out_name: str, build, schema, max_tokens, post
    ):
        path = self.out / out_name
        done = {r["id"] for r in read_jsonl(path)}
        todo = [x for x in items if x["id"] not in done]
        for i in range(0, len(todo), BATCH):
            batch = todo[i : i + BATCH]
            t = time.time()
            gens = self.generate([build(x) for x in batch], schema, max_tokens)
            rows = [post(x, gen) for x, gen in zip(batch, gens, strict=True)]
            append_jsonl(path, rows)
            self._record(
                stage,
                time.time() - t,
                len(batch),
                sum(gen["prompt_tokens"] for gen in gens),
                sum(gen["completion_tokens"] for gen in gens),
            )

    # ------------------------------------------------------------ B
    def extract(self, shard: int, n: int) -> None:
        chunks = read_jsonl(self.in_dir / "corpus.jsonl")[shard::n]
        items = [{"id": c["chunk_id"], "text": c["text"]} for c in chunks]

        def post(x, gen):
            edges, salvaged = P.parse_edges(gen["text"])
            return {
                "id": x["id"],
                "edges": edges,
                "salvaged": salvaged,
                **{k: gen[k] for k in gen if k != "text"},
                "raw": gen["text"],
            }

        self._batched(
            f"extract_{shard}",
            items,
            f"extract_{shard}.jsonl",
            lambda x: P.chat(P.EXTRACT_SYSTEM, P.EXTRACT_USER.format(text=x["text"])),
            P.EXTRACT_SCHEMA,
            4096,
            post,
        )

    # ------------------------------------------------------------ C 색인
    def _embed_texts(self, texts: list[str], max_length: int):
        import numpy as np
        import torch
        from transformers import AutoModel, AutoTokenizer

        tok = AutoTokenizer.from_pretrained(EMBED, revision=EMBED_REV)
        model = (
            AutoModel.from_pretrained(EMBED, revision=EMBED_REV, torch_dtype=torch.float16)
            .cuda()
            .eval()
        )
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        vecs = [None] * len(texts)
        with torch.no_grad():
            for i in range(0, len(order), 8):
                idx = order[i : i + 8]
                enc = tok(
                    [texts[j] for j in idx],
                    padding=True,
                    truncation=True,
                    max_length=max_length,
                    return_tensors="pt",
                ).to("cuda")
                cls = model(**enc).last_hidden_state[:, 0]
                cls = torch.nn.functional.normalize(cls.float(), dim=-1).cpu().numpy()
                for j, v in zip(idx, cls, strict=True):
                    vecs[j] = v
        del model
        torch.cuda.empty_cache()
        return np.stack(vecs)

    def embed(self) -> None:
        import numpy as np

        chunks = read_jsonl(self.in_dir / "corpus.jsonl")
        t = time.time()
        emb = self._embed_texts([c["text"] for c in chunks], 2048)
        np.save(self.out / "corpus_emb.npy", emb.astype("float32"))
        (self.out / "corpus_ids.json").write_text(json.dumps([c["chunk_id"] for c in chunks]))
        self._record("embed_corpus", time.time() - t, len(chunks), 0, 0)

    # ------------------------------------------------------------ 질문
    def questions(self) -> list[dict]:
        phrased = {r["id"]: r for r in read_jsonl(self.out / "phrased.jsonl")}
        qs = json.loads((self.in_dir / "questions.json").read_text(encoding="utf-8"))
        return [
            {
                "id": q["qid"],
                "question": phrased.get(q["qid"], {}).get("question", q["template_question"]),
                "q": q,
            }
            for q in qs
        ]

    def phrase(self) -> None:
        qs = json.loads((self.in_dir / "questions.json").read_text(encoding="utf-8"))
        items = [
            {
                "id": q["qid"],
                "template": q["template_question"],
                "entities": q["entities"],
                "group": q["group"],
            }
            for q in qs
        ]

        def post(x, gen):
            text = ((P.parse_json(gen["text"]) or {}).get("question") or "").strip()
            keep = [x["group"]] if "기업집단" in x["template"] else []
            ok = bool(text) and all(e in text for e in x["entities"] + keep)
            return {
                "id": x["id"],
                "question": text if ok else x["template"],
                "phrased_ok": ok,
                "raw": gen["text"],
            }

        self._batched(
            "phrase", items, "phrased.jsonl",
            lambda x: P.chat(P.PHRASE_SYSTEM, P.PHRASE_USER.format(question=x["template"])),
            P.PHRASE_SCHEMA, 256, post,
        )  # fmt: skip

    def route(self) -> None:
        doc = P.functions_doc()

        def post(x, gen):
            return {"id": x["id"], "call": P.route_to_call(P.parse_json(gen["text"])), "raw": gen["text"],
                    **{k: gen[k] for k in ("prompt_tokens", "completion_tokens")}}  # fmt: skip

        self._batched(
            "route", self.questions(), "route.jsonl",
            lambda x: P.chat(P.ROUTE_SYSTEM, P.ROUTE_USER.format(functions=doc, question=x["question"])),
            P.ROUTE_SCHEMA, 256, post,
        )  # fmt: skip

    # ------------------------------------------------------------ D
    def cypher(self) -> None:
        from ownership_graph.answers import build_graph
        from ownership_graph.cypher import load_kuzu, run

        gdoc = json.loads((self.in_dir / "graph_a.json").read_text(encoding="utf-8"))
        g = build_graph(gdoc["edges"])
        for n in gdoc["nodes"]:
            k = normalize(n["name"])
            if k not in g:
                g.add_node(k, name=n["name"])
        group_of = {normalize(n["name"]): n["group"] for n in gdoc["nodes"]}
        listed = {normalize(n["name"]) for n in gdoc["nodes"] if n["listed"]}
        _, conn = load_kuzu(g, group_of, listed)
        items = self.questions()
        path = self.out / "cypher.jsonl"
        if read_jsonl(path):
            return
        t = time.time()
        convs = [
            P.chat(
                P.CYPHER_SYSTEM,
                P.CYPHER_USER.format(schema=P.CYPHER_SCHEMA_DOC, question=x["question"]),
            )
            for x in items
        ]
        gens = self.generate(convs, P.CYPHER_SCHEMA, 512)
        rows, retry = [], []
        for x, conv, gen in zip(items, convs, gens, strict=True):
            q = ((P.parse_json(gen["text"]) or {}).get("cypher") or "").strip()
            res, err = run(conn, q) if q else (None, "빈 질의")
            row = {"id": x["id"], "cypher": q, "rows": res, "error": err, "repaired": False,
                   "prompt_tokens": gen["prompt_tokens"], "completion_tokens": gen["completion_tokens"]}  # fmt: skip
            rows.append(row)
            if err:
                retry.append((row, conv + [{"role": "assistant", "content": gen["text"]},
                                           {"role": "user", "content": P.CYPHER_REPAIR.format(cypher=q, error=err)}]))  # fmt: skip
        if retry:
            gens2 = self.generate([c for _, c in retry], P.CYPHER_SCHEMA, 512)
            for (row, _), gen in zip(retry, gens2, strict=True):
                q = ((P.parse_json(gen["text"]) or {}).get("cypher") or "").strip()
                res, err = run(conn, q) if q else (None, "빈 질의")
                row.update(
                    {"cypher_repaired": q, "rows": res, "error_after_repair": err, "repaired": True}
                )
                row["prompt_tokens"] += gen["prompt_tokens"]
                row["completion_tokens"] += gen["completion_tokens"]
        append_jsonl(path, rows)
        self._record(
            "cypher",
            time.time() - t,
            len(rows),
            sum(r["prompt_tokens"] for r in rows),
            sum(r["completion_tokens"] for r in rows),
        )

    # ------------------------------------------------------------ C
    def rag(self) -> None:
        import numpy as np

        chunks = {c["chunk_id"]: c for c in read_jsonl(self.in_dir / "corpus.jsonl")}
        emb_dir = self.out if (self.out / "corpus_emb.npy").exists() else self.in_dir
        emb = np.load(emb_dir / "corpus_emb.npy")
        ids = json.loads((emb_dir / "corpus_ids.json").read_text())
        items = self.questions()
        path = self.out / "rag.jsonl"
        if read_jsonl(path):
            return
        t = time.time()
        qemb = self._embed_texts([x["question"] for x in items], 512)
        self._record("embed_questions", time.time() - t, len(items), 0, 0)
        top = np.argsort(-(qemb @ emb.T), axis=1)[:, :RAG_TOP_K]
        for x, row in zip(items, top, strict=True):
            x["retrieved"] = [ids[j] for j in row]

        t = time.time()
        convs = []
        for x in items:
            ctx = "\n\n---\n\n".join(chunks[c]["text"] for c in x["retrieved"])
            user = P.RAG_USER.format(context=ctx, question=x["question"])
            convs.append(P.chat(P.RAG_SYSTEM, user))
        works = self.generate(convs, None, 1200)
        finals = self.generate(
            [
                [*c, {"role": "assistant", "content": w["text"]}, {"role": "user", "content": P.RAG_ANSWER}]
                for c, w in zip(convs, works, strict=True)
            ],
            None,
            64,
        )  # fmt: skip
        rows = [
            {
                "id": x["id"],
                "answer": P.short_answer(f["text"]),
                "raw": f["text"],
                "work": w["text"],
                "retrieved": x["retrieved"],
                "finish": w["finish"],
                **{k: w[k] + f[k] for k in ("prompt_tokens", "completion_tokens")},
            }
            for x, w, f in zip(items, works, finals, strict=True)
        ]
        append_jsonl(path, rows)
        self._record(
            "rag",
            time.time() - t,
            len(rows),
            sum(r["prompt_tokens"] for r in rows),
            sum(r["completion_tokens"] for r in rows),
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="in_dir", required=True)
    ap.add_argument("--out", dest="out_dir", required=True)
    ap.add_argument("stages", nargs="+")
    a = ap.parse_args()
    r = Runner(Path(a.in_dir), Path(a.out_dir))
    for st in a.stages:
        name, _, arg = st.partition(":")
        if name == "extract":
            i, n = (int(v) for v in arg.split("/"))
            r.extract(i, n)
        else:
            getattr(r, name)()


if __name__ == "__main__":
    main()
