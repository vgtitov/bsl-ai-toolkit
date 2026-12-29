"""kafka_look: защита сдвига группы, настройка контура. Брокер подменён, сеть не нужна."""
import sys
import types
from collections import namedtuple
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import kafka_look as kl  # noqa: E402

TP = namedtuple("TP", "topic partition offset")
LO, HI, CUR = {0: 10, 1: 0}, {0: 100, 1: 50}, {0: 60, 1: 20}


class Broker:
    """Группа g на топике T: позиции CUR, запись меняет их."""

    def __init__(self, state="EMPTY"):
        self.pos, self.state, self.writes = dict(CUR), state, 0

    def _done(self, value):
        return types.SimpleNamespace(result=lambda timeout=None: value)

    def list_topics(self, timeout):                       # запрос по имени создал бы топик на брокере
        return types.SimpleNamespace(topics={"T": types.SimpleNamespace(error=None, partitions={0: 0, 1: 1})})

    def describe_consumer_groups(self, names):
        return {names[0]: self._done(types.SimpleNamespace(state=types.SimpleNamespace(name=self.state)))}

    def alter_consumer_group_offsets(self, req):
        group, tps = req[0]
        self.writes += 1
        self.pos.update({tp.partition: tp.offset for tp in tps})
        return {group: self._done(None)}


@pytest.fixture
def broker(monkeypatch):
    b = Broker()
    fake = types.ModuleType("confluent_kafka")
    fake.TopicPartition, fake.ConsumerGroupTopicPartitions = TP, lambda g, tps=None: (g, tps)
    monkeypatch.setitem(sys.modules, "confluent_kafka", fake)
    monkeypatch.setattr(kl, "admin", lambda conf: b)
    monkeypatch.setattr(kl, "committed", lambda adm, g: {("T", p): o for p, o in b.pos.items()} if g == "g" else {})
    by_spec = {"earliest": LO, "latest": HI}
    monkeypatch.setattr(kl, "offsets", lambda adm, tps, spec: {("T", p): o for p, o in by_spec.get(spec, {0: 40, 1: -1}).items()})
    return b


def shift(*argv, prod=False):
    a = kl.build_parser().parse_args(["shift", *argv])
    return kl.cmd_shift({"conf": {}, "registry": None, "prod": prod}, a)


def test_plan_by_default_writes_nothing(broker, capsys):
    assert shift("g", "T", "--to", "0:40") == 0
    out = capsys.readouterr().out
    assert broker.writes == 0 and "перечитает 20" in out and "--to 0:60" in out and "ничего не записано" in out


def test_no_rollback_line_without_old_position(broker, capsys):
    broker.pos = {}
    assert shift("g", "T", "--to", "0:10") == 0
    assert "вернуть" not in capsys.readouterr().out


def test_apply_moves_and_verifies(broker):
    assert shift("g", "T", "--to", "0:40", "--apply") == 0
    assert broker.pos == {0: 40, 1: 20}


@pytest.mark.parametrize("argv, prod, text", [
    (["--to", "0:40", "--apply"], True, "--prod"),
    (["--to", "0:61", "--apply"], False, "--allow-skip"),
    (["--to", "0:5", "--apply"], False, "вне хранимого"),
    (["--to", "7:1", "--apply"], False, "раздела 7"),
    (["--to-time", "18.12.2026 09:22", "--apply"], False, "--allow-skip"),     # в разделе 1 после даты пусто: конец
])
def test_refusals_write_nothing(broker, argv, prod, text):
    with pytest.raises(SystemExit, match=text):
        shift("g", "T", *argv, prod=prod)
    assert broker.writes == 0 and broker.pos == CUR


def test_active_group_is_not_touched(broker):
    broker.state = "STABLE"
    with pytest.raises(SystemExit, match="STABLE"):
        shift("g", "T", "--to", "0:40", "--apply")
    assert broker.writes == 0


def test_unknown_group_by_time(broker):
    with pytest.raises(SystemExit, match="нет позиций"):
        shift("typo", "T", "--to-time", "2026-12-18", "--apply")
    assert broker.writes == 0


def test_unknown_topic_is_refused(broker):
    with pytest.raises(SystemExit, match="не найден"):
        kl.partitions(broker, "Опечатка")


def test_partition_without_position_needs_allow_skip():
    with pytest.raises(SystemExit, match="allow-skip"):
        kl.plan_shift({}, LO, HI, {0: 50}, False)
    assert kl.plan_shift({}, LO, HI, {0: 10}, False) == {0: 10}
    assert kl.plan_shift(CUR, LO, HI, {0: 60, 1: 21}, True) == {1: 21}


def test_contour_expands_env_and_defaults_to_prod(tmp_path, monkeypatch):
    (tmp_path / "ca.cer").write_text("x")
    cfg = tmp_path / "k.toml"
    cfg.write_text('[t]\nbrokers = "b:1"\n[t.options]\n"ssl.ca.location" = "${K_CERTS}/ca.cer"\n'
                   '[n]\nbrokers = "b:2"\nprod = false\n', encoding="utf-8")
    monkeypatch.setenv("KAFKA_CONTOURS_CONFIG", str(cfg))
    monkeypatch.delenv("K_CERTS", raising=False)
    with pytest.raises(SystemExit, match="K_CERTS"):
        kl.load_contour("t")
    monkeypatch.setenv("K_CERTS", str(tmp_path))
    c = kl.load_contour("t")
    assert c["prod"] is True and c["conf"]["ssl.ca.location"].endswith("ca.cer")
    assert kl.load_contour("n")["prod"] is False
    monkeypatch.setenv("K_CERTS", str(tmp_path / "нет"))
    with pytest.raises(SystemExit, match="нет файла"):
        kl.load_contour("t")
