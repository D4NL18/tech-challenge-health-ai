"""TDD F2 (red): formatter. Falha ate existir finetuning.preprocessing.formatter."""
from __future__ import annotations

from finetuning.preprocessing.formatter import stratified_group_split, to_messages
from finetuning.schemas import CorpusRecord, TaskType

SYS = "SISTEMA"


def rec(i, task=TaskType.FAQ_MEDICO, inp=""):
    return CorpusRecord(id=f"id{i}", source="t", task_type=task, instruction=f"Pergunta {i}?",
                        input=inp, output=f"Resposta {i}")


class TestToMessages:
    def test_structure(self):
        out = to_messages(rec(1), SYS)
        assert [m["role"] for m in out["messages"]] == ["system", "user", "assistant"]
        assert out["messages"][0]["content"] == SYS
        assert out["messages"][2]["content"] == "Resposta 1"
        assert "meta" in out

    def test_input_joined_into_user(self):
        user = to_messages(rec(1, inp="CONTEXTO X"), SYS)["messages"][1]["content"]
        assert "Pergunta 1?" in user and "CONTEXTO X" in user

    def test_no_input_user_is_instruction(self):
        assert to_messages(rec(1), SYS)["messages"][1]["content"] == "Pergunta 1?"

    def test_meta_has_id_and_task(self):
        meta = to_messages(rec(1), SYS)["meta"]
        assert meta["id"] == "id1" and meta["task_type"] == "faq_medico"

    def test_model_agnostic_no_chat_tokens(self):
        txt = str(to_messages(rec(1), SYS)["messages"])
        assert "<|" not in txt and "[INST]" not in txt


def _dataset():
    rs, docs, n = [], {}, 0
    for task in (TaskType.FAQ_MEDICO, TaskType.LAUDO):
        for d in range(20):
            for _ in range(3):
                n += 1
                r = rec(n, task=task)
                docs[r.id] = f"{task.value}-d{d}"
                rs.append(r)
    return rs, docs


class TestSplit:
    def _split(self, seed=42):
        rs, docs = _dataset()
        return rs, docs, stratified_group_split(
            rs, ratios=(0.8, 0.1, 0.1), group_key=lambda r: docs[r.id], seed=seed)

    def test_partition_all_records(self):
        rs, _, (tr, va, te) = self._split()
        assert sorted(r.id for r in tr + va + te) == sorted(r.id for r in rs)

    def test_no_group_intersection(self):
        _, docs, (tr, va, te) = self._split()
        g = [{docs[r.id] for r in s} for s in (tr, va, te)]
        assert not (g[0] & g[1]) and not (g[0] & g[2]) and not (g[1] & g[2])

    def test_approximate_ratios(self):
        rs, _, (tr, va, te) = self._split()
        assert 0.7 <= len(tr) / len(rs) <= 0.9 and len(va) > 0 and len(te) > 0

    def test_deterministic_and_seed_sensitive(self):
        def ids(s):
            return [[r.id for r in x] for x in s]
        same_seed_a = ids(self._split(42)[2])
        same_seed_b = ids(self._split(42)[2])
        other_seed = ids(self._split(1)[2])
        assert same_seed_a == same_seed_b
        assert same_seed_a != other_seed

    def test_stratified_both_tasks_in_each_split(self):
        _, _, splits = self._split()
        for s in splits:
            assert {r.task_type for r in s} == {TaskType.FAQ_MEDICO, TaskType.LAUDO}

    def test_group_key_as_attribute_name(self):
        rs, _ = _dataset()
        out = stratified_group_split(rs, ratios=(0.8, 0.1, 0.1), group_key="id", seed=1)
        assert sum(len(s) for s in out) == len(rs)


class TestSplitCrossTask:
    """B1: um documento com registros de tarefas diferentes fica inteiro em um unico split."""

    def test_group_is_global_across_tasks(self):
        rs, docs, n = [], {}, 0
        for d in range(30):
            for task in (TaskType.FAQ_MEDICO, TaskType.PROTOCOL_QA):
                for _ in range(2):
                    n += 1
                    r = rec(n, task=task)
                    docs[r.id] = f"doc{d}"
                    rs.append(r)
        splits = stratified_group_split(rs, ratios=(0.8, 0.1, 0.1), group_key=lambda r: docs[r.id], seed=7)
        g = [{docs[r.id] for r in s} for s in splits]
        assert not (g[0] & g[1]) and not (g[0] & g[2]) and not (g[1] & g[2])
        assert sum(len(s) for s in splits) == len(rs)
        assert all(len(s) > 0 for s in splits)
        assert 0.7 <= len(splits[0]) / len(rs) <= 0.9
