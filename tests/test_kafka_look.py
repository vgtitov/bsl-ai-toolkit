"""kafka_look: защита сдвига группы, настройка контура. Брокер подменён, сеть не нужна."""
import builtins
import json
import os
import runpy
import stat
import sys
import types
from collections import namedtuple
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import kafka_look as kl  # noqa: E402
import kafka_msg  # noqa: E402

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
        self.writes += 1
        pytest.fail("dry-run must never call a write API")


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
    assert broker.writes == 0 and "перечитает 20" in out and "ничего не записано" in out
    assert "--apply" not in out


def test_plan_reports_missing_old_position(broker, capsys):
    broker.pos = {}
    assert shift("g", "T", "--to", "0:10") == 0
    assert "позиции не было" in capsys.readouterr().out


def test_apply_refused_even_for_known_empty_group(broker):
    with pytest.raises(SystemExit, match="только план"):
        shift("g", "T", "--to", "0:40", "--apply")
    assert broker.writes == 0 and broker.pos == CUR


@pytest.mark.parametrize("argv, text", [
    (["--to", "0:61"], "--allow-skip"),
    (["--to", "0:5"], "вне хранимого"),
    (["--to", "7:1"], "раздела 7"),
    (["--to-time", "18.12.2026 09:22"], "--allow-skip"),     # в разделе 1 после даты пусто: конец
])
def test_invalid_plan_writes_nothing(broker, argv, text):
    with pytest.raises(SystemExit, match=text):
        shift("g", "T", *argv)
    assert broker.writes == 0 and broker.pos == CUR


def test_active_group_can_only_be_observed(broker, capsys):
    broker.state = "STABLE"
    assert shift("g", "T", "--to", "0:40") == 0
    assert "STABLE" in capsys.readouterr().out
    assert broker.writes == 0


def test_unknown_group_by_time(broker):
    with pytest.raises(SystemExit, match="нет позиций"):
        shift("typo", "T", "--to-time", "2026-12-18")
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


@pytest.mark.parametrize("flags", [[], ["--prod"], ["--prod", "--allow-skip"]])
def test_safety_apply_refused_before_contour_or_client(monkeypatch, flags):
    def unexpected(*args):
        pytest.fail("must reject before inspecting the configured target")

    monkeypatch.setattr(kl, "load_contour", unexpected)
    with pytest.raises(SystemExit, match="только план"):
        kl.main(["shift", "sample", "Sample", "--to", "0:10", "--apply", *flags])


@pytest.mark.parametrize("option", ["bootstrap.servers", "metadata.broker.list"])
def test_safety_contour_cannot_override_broker_destination(tmp_path, monkeypatch, option):
    cfg = tmp_path / "sample.toml"
    cfg.write_text('[sample]\nbrokers = "primary.invalid:9092"\n[sample.options]\n'
                   f'"{option}" = "second.invalid:9092"\n', encoding="utf-8")
    monkeypatch.setenv("KAFKA_CONTOURS_CONFIG", str(cfg))
    with pytest.raises(SystemExit, match="bootstrap.servers"):
        kl.load_contour("sample")


def test_safety_config_error_does_not_echo_file_path(tmp_path, monkeypatch):
    cfg = tmp_path / "opaque-fixture-marker"
    monkeypatch.setenv("KAFKA_CONTOURS_CONFIG", str(cfg))
    with pytest.raises(SystemExit) as exc:
        kl.load_contour("sample")
    assert cfg.name not in str(exc.value)


def test_safety_apply_does_not_load_observation_dependencies(monkeypatch):
    original_import = builtins.__import__

    def reject_metadata_tool(name, *args, **kwargs):
        if name == "kafka_msg":
            pytest.fail("rejected apply need not load the observation/configuration helper")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_metadata_tool)
    monkeypatch.setattr(sys, "argv", [kl.__file__, "shift", "sample", "Sample", "--to", "0:10", "--apply"])
    with pytest.raises(SystemExit, match="только план"):
        runpy.run_path(kl.__file__, run_name="__main__")


class FetchError(str):
    def code(self) -> int:
        return -1


def fixture_message(p: int = 0, offset: int = 9, when: int = 1000, error: bool = False):
    return types.SimpleNamespace(error=lambda: FetchError("opaque-fetch-marker") if error else None,
                                 partition=lambda: p, offset=lambda: offset, timestamp=lambda: (1, when),
                                 key=lambda: b"synthetic-key", value=lambda: b"synthetic-body",
                                 headers=lambda: [("field", b"synthetic-header")])


@pytest.fixture
def fake_read(monkeypatch):
    fake = types.ModuleType("confluent_kafka")
    fake.TopicPartition = TP
    fake.KafkaError = types.SimpleNamespace(_PARTITION_EOF=-191)
    fake.KafkaException = type("KafkaException", (Exception,), {})
    monkeypatch.setitem(sys.modules, "confluent_kafka", fake)
    monkeypatch.setattr(kl, "admin", lambda conf: object())
    monkeypatch.setattr(kl, "partitions", lambda adm, topic, **kwargs: [0])
    monkeypatch.setattr(kl, "offsets", lambda adm, tps, spec, **kwargs:
                        {tp: {"earliest": 0, "latest": 10}.get(spec, 8) for tp in tps})

    def run(*messages, args=(), prod=True, metadata_error_after=None):
        stream = iter(messages)
        polls = []
        clock = [0.0]

        def poll(timeout):
            polls.append(timeout)
            clock[0] += 0.1
            m = next(stream, None)
            if m is None:
                clock[0] += timeout
            return m

        fake_consumer = types.SimpleNamespace(assign=lambda tps: None, close=lambda: None, poll=poll)
        monkeypatch.setattr(kl, "time", types.SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
        monkeypatch.setattr(kl, "consumer", lambda conf: fake_consumer)
        if metadata_error_after is not None:
            def failing_admin(conf):
                clock[0] = metadata_error_after
                raise fake.KafkaException("opaque-admin-marker")
            monkeypatch.setattr(kl, "admin", failing_admin)
        opts = kl.build_parser().parse_args(["read", "Sample", "--timeout", "1", *args])
        ctx = {"conf": {}, "registry": None, "prod": prod}
        return kl.cmd_read(ctx, opts), polls

    return run


@pytest.mark.parametrize("prod,mode", [(True, ()), (False, ("--meta",))])
def test_safety_redacted_stdout_omits_all_payload_fields(fake_read, capsys, prod, mode):
    fake_read(fixture_message(), args=mode, prod=prod)
    record = json.loads(capsys.readouterr().out)
    assert {"key", "headers", "value"}.isdisjoint(record)


def test_safety_export_is_private_and_stdout_redacted(fake_read, tmp_path, capsys):
    dest = tmp_path / "export.jsonl"
    saved_umask = os.umask(0o022)
    try:
        fake_read(fixture_message(), args=("--out", str(dest)))
    finally:
        os.umask(saved_umask)
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600
    assert json.loads(dest.read_text(encoding="utf-8"))["value"] == "synthetic-body"
    assert "synthetic-" not in capsys.readouterr().out


def test_safety_export_preserves_existing_file(fake_read, tmp_path):
    dest = tmp_path / "export.jsonl"
    dest.write_text("existing-synthetic-fixture", encoding="utf-8")
    result, _ = fake_read(fixture_message(), args=("--out", str(dest)))
    assert result == 1
    assert dest.read_text(encoding="utf-8") == "existing-synthetic-fixture"


@pytest.mark.parametrize("flag", ["--grep", "--key"])
def test_safety_prod_rejects_payload_filters(fake_read, flag):
    with pytest.raises(SystemExit, match="фильтр"):
        fake_read(fixture_message(), args=(flag, "opaque-fixture-marker"))


def test_safety_excludes_snapshot_high_watermark(fake_read, capsys):
    status, polls = fake_read(fixture_message(offset=10))
    assert status == 0 and len(polls) == 1 and not capsys.readouterr().out


def test_safety_time_filter_does_not_assume_timestamp_order(fake_read, capsys, monkeypatch):
    monkeypatch.setattr(kl, "parse_when", lambda s: 2000)
    status, _ = fake_read(fixture_message(offset=8, when=2500), fixture_message(when=1000),
                          args=("--to", "1970-01-02"), prod=False)
    assert status == 0 and json.loads(capsys.readouterr().out)["offset"] == 9


def test_safety_lower_time_bound_applies_to_every_record(fake_read, capsys, monkeypatch):
    monkeypatch.setattr(kl, "parse_when", lambda s: 2000)
    status, _ = fake_read(fixture_message(offset=8, when=1000), fixture_message(when=2500),
                          args=("--from", "1970-01-02"), prod=False)
    assert status == 0 and json.loads(capsys.readouterr().out)["offset"] == 9


def test_safety_end_of_sparse_snapshot_is_not_a_fetch_error(fake_read, capsys):
    eof = fixture_message(offset=10)
    eof.error = lambda: types.SimpleNamespace(code=lambda: -191)
    status, polls = fake_read(fixture_message(offset=8), eof)
    assert status == 0 and len(polls) == 2 and json.loads(capsys.readouterr().out)["offset"] == 8


def test_safety_fetch_error_not_success_and_no_raw_diagnostic(fake_read, capsys):
    status, _ = fake_read(fixture_message(error=True))
    assert status == 1 and "opaque-fetch-marker" not in capsys.readouterr().err


def test_safety_incomplete_timeout_is_nonzero(fake_read, capsys):
    status, polls = fake_read()
    assert status == 2 and max(polls) <= 1 and "не завершено" in capsys.readouterr().err


@pytest.mark.parametrize("after,expected", [(1.1, 2), (0.1, 1)])
def test_safety_metadata_error_distinguishes_elapsed_budget(fake_read, capsys, after, expected):
    status, polls = fake_read(metadata_error_after=after)
    assert status == expected and not polls and "opaque-admin-marker" not in capsys.readouterr().err


def test_safety_export_refuses_nonprivate_directory(fake_read, tmp_path):
    shared = tmp_path / "not-private"
    shared.mkdir()
    shared.chmod(0o755)
    dest = shared / "export.jsonl"
    result, polls = fake_read(fixture_message(), args=("--out", str(dest)))
    assert result == 1 and not dest.exists() and not polls


@pytest.mark.parametrize("options", [["--timeout", "0"], ["--limit", "-1"], ["--last", "0"],
                                     ["--partition", "-1"], ["--timeout", "999999"]])
def test_safety_bounds_rejected_by_parser(options):
    with pytest.raises(SystemExit):
        kl.build_parser().parse_args(["read", "Sample", *options])


def test_safety_meta_and_export_cannot_both_be_requested(fake_read, tmp_path):
    dest = tmp_path / "not-created.jsonl"
    with pytest.raises(SystemExit):
        fake_read(fixture_message(), args=("--meta", "--out", str(dest)))
    assert not dest.exists()


def test_safety_filtered_read_has_separate_scan_budget(fake_read, capsys, monkeypatch):
    monkeypatch.setattr(kl, "MAX_READ_SCANS", 3, raising=False)
    status, polls = fake_read(*(fixture_message(offset=o) for o in range(5, 10)),
                              args=("--grep", "absent-fixture"), prod=False)
    assert status == 2 and len(polls) == 3 and not capsys.readouterr().out


def test_safety_registry_lookup_receives_remaining_budget(monkeypatch):
    timeouts = []

    def schema_stub(url, *, timeout=20):
        timeouts.append(timeout)
        return {"schema": '"string"'}

    monkeypatch.setattr(kafka_msg, "_get_json", schema_stub)
    monkeypatch.setattr(kafka_msg, "parse_schema", lambda raw: raw)
    monkeypatch.setattr(kafka_msg, "decode", lambda schema, raw: ("sample",))
    decoder = kl.Decoder("https://registry.invalid")
    decoder(b"\0\0\0\0\x01fixture", timeout=0.25)
    assert timeouts == [0.25]
