# /// script
# dependencies = ["confluent-kafka>=2.5", "fastavro>=1.9"]
# ///
"""Kafka глазами разработчика 1С: топики, сообщения (AVRO сразу в JSON), отставание и позиции групп, сдвиг группы.

  uv run scripts/kafka_look.py [--env КОНТУР] <команда> ...

  topics [маска]                     топики по подстроке
  info <топик>                       разделы: начало, конец, время последнего сообщения
  groups [маска] [--all]             группы-потребители и отставание по топикам
  group <группа> <топик>             позиция группы по разделам и время сообщения, на котором она стоит
  rate [маска] [--seconds N]         скорость чтения групп против притока за интервал
  read <топик> [--last N | --from ДАТА [--to ДАТА] | --offset P:O] [--partition P] [--key K] [--grep ТЕКСТ]
               [--limit N] [--meta] [--out ФАЙЛ.jsonl]
  schema <id | субъект> | subjects [маска]
  shift <группа> <топик> --to-time ДАТА | --to P:O [--to P:O]   показать план сдвига, без записи

Чтение не вступает в группы и не фиксирует смещений. В боевом контуре stdout содержит только метаданные;
ключи, заголовки и тела — только в новый файл по --out в доверенном приватном каталоге (POSIX, без ACL на общий
доступ). Фильтры по содержимому в боевом
контуре недоступны. --meta также исключает ключи, заголовки и тела. Код read: 0 — завершено, 2 — не до конца
из-за лимита или времени, 1 — ошибка; файл неполного чтения остаётся приватным.

`shift` только показывает план. --apply отвергается до выбора контура; инструмент не изменяет позиции групп.
--allow-skip разрешает включить в план перемотку вперёд, но не разрешает запись.

Контуры — TOML по пути из env KAFKA_CONTOURS_CONFIG; ${ПЕРЕМЕННАЯ} берётся из окружения или .env:
  [test]
  brokers = "broker.example:9093"
  registry = "http://registry.example:8081"
  prod = false
  [test.options]                     # любые параметры librdkafka
  "security.protocol" = "ssl"
  "ssl.ca.location" = "${KAFKA_CERT_DIR}/test/ca.cer"
Даты — "ДД.ММ.ГГГГ ЧЧ:ММ" или "ГГГГ-ММ-ДД ЧЧ:ММ", местное время этой машины.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import tomllib
import urllib.parse
from contextlib import ExitStack
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))

TIMEOUT = 30
MAX_READ_SCANS = 10_000


# ---------- контур ----------

def load_contour(name: str) -> dict:
    path = os.environ.get("KAFKA_CONTOURS_CONFIG")
    if not path:
        raise SystemExit("нет KAFKA_CONTOURS_CONFIG (TOML с контурами Kafka) в .env/env")
    try:
        config = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise SystemExit("KAFKA_CONTOURS_CONFIG: не удалось прочитать TOML контура") from None
    c = config.get(name)
    if not isinstance(c, dict):
        raise SystemExit("нет настройки выбранного контура")
    brokers = c.get("brokers")
    if not isinstance(brokers, str) or not brokers.strip():
        raise SystemExit("контур: требуется непустое поле brokers")
    configured = c.get("options", {})
    if not isinstance(configured, dict):
        raise SystemExit("контур: options должны быть таблицей TOML")
    if {"bootstrap.servers", "metadata.broker.list"} & configured.keys():
        raise SystemExit("контур: bootstrap.servers в options запрещён; укажите brokers")
    options = {}
    for key, value in configured.items():
        if isinstance(value, str):
            for var in re.findall(r"\$\{(\w+)\}", value):
                if not os.environ.get(var):
                    raise SystemExit(f"контур: не задана переменная {var} (.env/env)")
                value = value.replace("${%s}" % var, os.environ[var])
            if key.endswith(".location") and not Path(value).is_file():
                raise SystemExit("контур: нет файла для параметра .location")
        options[key] = value
    # не указано — считаем боевым: ошибка в настройке не должна снимать защиту
    return {"conf": {"bootstrap.servers": brokers, **options}, "registry": c.get("registry"),
            "prod": c.get("prod", True) is not False}


def consumer(conf):
    from confluent_kafka import Consumer
    # group.id клиент требует всегда; в режиме assign в группу не вступаем и ничего не фиксируем
    return Consumer({**conf, "group.id": "kafka-look-noncommit", "enable.auto.commit": False,
                     "enable.auto.offset.store": False, "auto.offset.reset": "error",
                     "allow.auto.create.topics": False, "enable.partition.eof": True, "log_level": 0})


def admin(conf):
    from confluent_kafka.admin import AdminClient
    return AdminClient({**conf, "log_level": 0})


def partitions(adm, topic: str, *, timeout: float = TIMEOUT) -> list[int]:
    # полный список, а не list_topics(topic): запрос по имени СОЗДАЁТ топик, если на брокере включено автосоздание
    t = adm.list_topics(timeout=timeout).topics.get(topic)
    if t is None or t.error is not None:
        raise SystemExit(f"топик {topic} не найден или нет доступа")
    return sorted(t.partitions)


def offsets(adm, tps, spec, *, timeout: float = TIMEOUT) -> dict:
    """{(топик, раздел): смещение} одним запросом; spec — 'latest', 'earliest' или время в мс."""
    from confluent_kafka import TopicPartition
    from confluent_kafka.admin import OffsetSpec
    s = OffsetSpec.for_timestamp(spec) if isinstance(spec, int) else getattr(OffsetSpec, spec)()
    if not tps:
        return {}
    deadline = time.monotonic() + timeout
    done = adm.list_offsets({TopicPartition(t, p): s for t, p in tps}, request_timeout=timeout)
    return {(tp.topic, tp.partition): f.result(timeout=max(0, deadline - time.monotonic())).offset
            for tp, f in done.items()}


def committed(adm, group) -> dict:
    """{(топик, раздел): позиция группы}; разделы без позиции пропущены."""
    from confluent_kafka import ConsumerGroupTopicPartitions
    r = adm.list_consumer_group_offsets([ConsumerGroupTopicPartitions(group)])[group].result(timeout=TIMEOUT)
    return {(tp.topic, tp.partition): tp.offset for tp in r.topic_partitions if tp.offset >= 0}


def group_names(adm, mask):
    names = [g.group_id for g in adm.list_consumer_groups().result(timeout=TIMEOUT).valid]
    return sorted(n for n in names if (mask or "").lower() in n.lower())


def ts(ms):
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%d.%m.%Y %H:%M:%S") if ms and ms > 0 else "-"


def parse_when(s: str) -> int:
    for f in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(dt.datetime.strptime(s, f).timestamp() * 1000)
        except ValueError:
            pass
    raise argparse.ArgumentTypeError(f"не понял дату «{s}», пример: \"21.12.2026 09:00\"")


def parse_po(s: str):
    m = re.fullmatch(r"(\d+):(\d+)", s)
    if not m:
        raise argparse.ArgumentTypeError(f"нужно РАЗДЕЛ:СМЕЩЕНИЕ, а не «{s}»")
    return int(m[1]), int(m[2])


# ---------- просмотр ----------

def cmd_topics(c, a):
    names = sorted(t for t in admin(c["conf"]).list_topics(timeout=TIMEOUT).topics if (a.mask or "").lower() in t.lower())
    print(*names, f"-- топиков: {len(names)}", sep="\n")


def time_at(cons, topic, partition, offset):
    """(время, размер) сообщения на смещении; тело не показываем."""
    from confluent_kafka import TopicPartition
    cons.assign([TopicPartition(topic, partition, offset)])
    m = cons.poll(15)
    return (m.timestamp()[1], len(m.value() or b"")) if m and not m.error() else (0, 0)


def cmd_info(c, a):
    adm, cons = admin(c["conf"]), consumer(c["conf"])
    tps = [(a.topic, p) for p in partitions(adm, a.topic)]
    lo, hi = offsets(adm, tps, "earliest"), offsets(adm, tps, "latest")
    for tp in tps:
        when = ts(time_at(cons, *tp, hi[tp] - 1)[0]) if hi[tp] > lo[tp] else "-"
        print(f"[{tp[1]}] начало {lo[tp]} конец {hi[tp]} сообщений {hi[tp] - lo[tp]} последнее {when}")
    cons.close()
    print(f"-- всего сообщений {sum(hi.values()) - sum(lo.values())}")


def cmd_groups(c, a):
    adm = admin(c["conf"])
    names = group_names(adm, a.mask)
    states = adm.describe_consumer_groups(names) if names else {}
    for g in names:
        try:
            pos = committed(adm, g)
            hi = offsets(adm, list(pos), "latest")
            state = states[g].result(timeout=TIMEOUT).state.name
        except Exception:                            # нет прав на одну группу — остальные показываем
            print(f"{g}: не удалось получить позиции", file=sys.stderr)
            continue
        lag = {}
        for tp, o in pos.items():
            lag[tp[0]] = lag.get(tp[0], 0) + max(0, hi[tp] - o)
        shown = sorted(((n, t) for t, n in lag.items() if n or a.all), reverse=True)
        if shown or a.all:
            print(f"{g} ({state}): " + ", ".join(f"{t} отставание {n}" for n, t in shown))
    print(f"-- групп по маске «{a.mask or ''}»: {len(names)}")


def cmd_group(c, a):
    adm, cons = admin(c["conf"]), consumer(c["conf"])
    pos = {tp: o for tp, o in committed(adm, a.group).items() if tp[0] == a.topic}
    if not pos:
        raise SystemExit(f"у группы {a.group} нет позиций по {a.topic}: имя с ошибкой или потребитель хранит их у себя")
    hi = offsets(adm, list(pos), "latest")
    for tp in sorted(pos):
        when, size = time_at(cons, *tp, pos[tp]) if pos[tp] < hi[tp] else (0, 0)
        print(f"[{tp[1]}] позиция {pos[tp]} конец {hi[tp]} отставание {max(0, hi[tp] - pos[tp])}"
              + (f" стоит на {ts(when)}, {size} Б" if when else ""))
    cons.close()


def cmd_rate(c, a):
    adm = admin(c["conf"])
    names = group_names(adm, a.mask)

    def snap():
        pos = {(g, *tp): o for g in names for tp, o in committed(adm, g).items()}
        hi = offsets(adm, list({k[1:] for k in pos}), "latest")
        return {k: (o, hi[k[1:]]) for k, o in pos.items()}, time.time()

    before, t0 = snap()
    time.sleep(a.seconds)
    after, t1 = snap()
    total = {}
    for k in after.keys() & before.keys():
        s = total.setdefault(k[:2], [0, 0, 0])
        for i, d in enumerate((after[k][0] - before[k][0], after[k][1] - before[k][1], max(0, after[k][1] - after[k][0]))):
            s[i] += d
    minutes = (t1 - t0) / 60
    print(f"за {t1 - t0:.0f} с: группа / топик: прочитано в минуту | приток в минуту | отставание")
    for (g, t), (read, came, lag) in sorted(total.items()):
        if read or came or lag:
            print(f"{g} / {t}: {read / minutes:.0f} | {came / minutes:.0f} | {lag}")


class ReadError(RuntimeError):
    """A read failed; callers should not print input or upstream error text."""


class Decoder:
    def __init__(self, url):
        import kafka_msg
        self.km = kafka_msg
        self.reg, self.cache = kafka_msg.Registry(url) if url else None, {}

    def __call__(self, raw: bytes | None, *, timeout: float = TIMEOUT) -> tuple[object, int | None]:
        """(значение, id схемы): Confluent AVRO по реестру, иначе JSON или текст как есть."""
        if raw is None:
            return None, None
        if len(raw) >= 5 and raw[0] == 0:
            sid = int.from_bytes(raw[1:5], "big")
            try:
                if self.reg is None:
                    raise ReadError("реестр не задан")
                if sid not in self.cache:
                    self.cache[sid] = self.km.parse_schema(self.reg.by_id(sid, timeout=timeout))
                return self.km.decode(self.cache[sid], raw[5:])[0], sid
            except TimeoutError:
                raise
            except (Exception, SystemExit):
                raise ReadError("не удалось разобрать сообщение по схеме") from None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"<двоичные данные {len(raw)} Б>", None
        try:
            return json.loads(text), None
        except ValueError:
            return text, None


def dumps(o):
    return json.dumps(o, ensure_ascii=False, default=str)


def remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return min(TIMEOUT, left)


def open_export(path: str) -> TextIO:
    """Open a new export without following an existing leaf or weakening permissions."""
    if (os.name != "posix" or os.open not in os.supports_dir_fd
            or not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW")):
        raise ReadError("экспорт требует POSIX с поддержкой приватного файла")
    dest = Path(path)
    directory = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent = os.fstat(directory)
        if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
            raise ReadError("для экспорта нужен собственный приватный каталог")
        return open(dest.name, "x", encoding="utf-8",
                    opener=lambda name, flags: os.open(name, flags, 0o600, dir_fd=directory))
    finally:
        os.close(directory)


def cmd_read(c: dict, a: argparse.Namespace) -> int:
    from confluent_kafka import KafkaError, KafkaException, TopicPartition

    if c["prod"] and (a.key is not None or a.grep is not None):
        raise SystemExit("фильтр по содержимому в боевом контуре недоступен")
    if a.meta and a.out:
        raise SystemExit("--meta и --out нельзя использовать вместе")
    if a.from_ is not None and a.to is not None and a.from_ > a.to:
        raise SystemExit("начало интервала позже конца")
    if a.offset and a.partition is not None and a.offset[0] != a.partition:
        raise SystemExit("--partition не совпадает с разделом --offset")
    deadline = time.monotonic() + a.timeout
    show_payload = not (a.meta or a.out or c["prod"])
    scanned = shown = 0
    try:
        adm = admin(c["conf"])
        known = partitions(adm, a.topic, timeout=remaining(deadline))
        parts = [a.offset[0]] if a.offset else known if a.partition is None else [a.partition]
        if not set(parts).issubset(known):
            raise ReadError("раздел не найден")
        tps = [(a.topic, p) for p in parts]

        def lookup(spec: str | int) -> dict:
            found = offsets(adm, tps, spec, timeout=remaining(deadline))
            if found.keys() != set(tps):
                raise ReadError("не получены позиции всех разделов")
            return found

        lo, hi = lookup("earliest"), lookup("latest")
        by_time = lookup(a.from_) if a.from_ is not None else None
        start, stop = {}, {}
        for tp in tps:
            if lo[tp] < 0 or hi[tp] < lo[tp]:
                raise ReadError("неверный диапазон раздела")
            o = a.offset[1] if a.offset else by_time[tp] if by_time is not None else hi[tp] - a.last
            if by_time is not None and o < 0:
                continue  # после этой даты записей нет
            if a.offset and o < lo[tp]:
                raise ReadError("запрошенное смещение больше недоступно")
            o = max(o, lo[tp])
            if o < hi[tp]:
                start[tp[1]], stop[tp[1]] = o, hi[tp]

        decode = Decoder(c["registry"]) if show_payload or a.out or a.grep or a.key is not None else None
        with ExitStack() as stack:
            remaining(deadline)
            out = stack.enter_context(open_export(a.out)) if a.out else None
            if stop:
                cons = consumer(c["conf"])
                stack.callback(cons.close)
                cons.assign([TopicPartition(a.topic, p, o) for p, o in start.items()])
            while stop and shown < a.limit and scanned < MAX_READ_SCANS:
                m = cons.poll(min(1.0, remaining(deadline)))
                if m is None:
                    continue
                remaining(deadline)
                err = m.error()
                p, o = m.partition(), m.offset()
                if err and err.code() == KafkaError._PARTITION_EOF:
                    if p in stop and o >= stop[p]:
                        del stop[p]
                    continue
                if err:
                    raise ReadError("брокер не вернул запись")
                scanned += 1
                if p not in stop or o < start[p]:
                    continue
                high = stop[p]
                if o >= high - 1:
                    del stop[p]
                when = m.timestamp()[1]
                if (o >= high or (a.from_ is not None and when < a.from_)
                        or (a.to is not None and (when < 0 or when > a.to))):
                    continue
                raw = m.value()
                sid = int.from_bytes(raw[1:5], "big") if raw and len(raw) >= 5 and raw[0] == 0 else None
                rec = {"partition": p, "offset": o, "time": ts(when), "schema_id": sid, "size": len(raw or b"")}
                if decode is not None:
                    key = decode(m.key(), timeout=remaining(deadline))[0]
                    if a.key is not None and str(key) != a.key:
                        continue
                    if show_payload or out or a.grep is not None:
                        body, _ = decode(raw, timeout=remaining(deadline))
                        heads = {k: v.decode("utf-8", "replace") if v else None for k, v in m.headers() or []}
                        if a.grep is not None and a.grep.lower() not in (dumps(key) + dumps(body) + dumps(heads)).lower():
                            continue
                        remaining(deadline)
                        payload = {**rec, "key": key, "headers": heads, "value": body}
                        if out:
                            out.write(dumps(payload) + "\n")
                        if show_payload:
                            rec = payload
                shown += 1
                print(dumps(rec))
    except TimeoutError:
        print(f"-- чтение не завершено: таймаут; просмотрено {scanned}, выведено {shown}", file=sys.stderr)
        return 2
    except (KafkaException, OSError, ReadError) as e:
        if time.monotonic() >= deadline:
            print(f"-- чтение не завершено: таймаут; просмотрено {scanned}, выведено {shown}", file=sys.stderr)
            return 2
        detail = str(e) if isinstance(e, ReadError) else "запрос чтения или экспорт не завершён"
        print(f"-- ошибка чтения: {detail}; просмотрено {scanned}, выведено {shown}", file=sys.stderr)
        return 1
    print(f"-- просмотрено {scanned}, выведено {shown}"
          + ("; чтение не завершено: достигнут лимит" if stop else ""), file=sys.stderr)
    return 2 if stop else 0


def cmd_subjects(c, a):
    import kafka_msg as km
    names = sorted(s for s in km._get_json(km.Registry(c["registry"]).url + "/subjects") if (a.mask or "").lower() in s.lower())
    print(*names, f"-- субъектов: {len(names)}", sep="\n")


def cmd_schema(c, a):
    import kafka_msg as km
    url = km.Registry(c["registry"]).url
    sch = km._get_json(f"{url}/schemas/ids/{a.what}" if a.what.isdigit()
                       else f"{url}/subjects/{urllib.parse.quote(a.what)}/versions/latest")
    print(json.dumps(json.loads(sch["schema"]), ensure_ascii=False, indent=2))


# ---------- сдвиг группы ----------

def plan_shift(cur: dict, lo: dict, hi: dict, target: dict, allow_skip: bool) -> dict:
    """{раздел: новая позиция}, только изменения. Недопустимая цель — SystemExit, частично не сдвигаем."""
    plan = {}
    for p, new in sorted(target.items()):
        if p not in hi:
            raise SystemExit(f"раздела {p} в топике нет")
        if not lo[p] <= new <= hi[p]:
            raise SystemExit(f"раздел {p}: {new} вне хранимого диапазона {lo[p]}..{hi[p]}")
        old = cur.get(p)
        if new == old:
            continue
        if (new > old if old is not None else new > lo[p]) and not allow_skip:
            raise SystemExit(f"раздел {p}: {old} -> {new} — вперёд, сообщения между ними группа не прочтёт. "
                             "Осознанно — --allow-skip")
        plan[p] = new
    return plan


def require_plan_only(a: argparse.Namespace) -> None:
    if a.apply:
        raise SystemExit("shift: доступен только план; запись отключена")


def cmd_shift(c: dict, a: argparse.Namespace) -> int:
    require_plan_only(a)
    adm = admin(c["conf"])
    tps = [(a.topic, p) for p in partitions(adm, a.topic)]

    def by_part(d):
        return {p: o for (t, p), o in d.items() if t == a.topic}

    def current():
        return by_part(committed(adm, a.group))

    lo, hi = by_part(offsets(adm, tps, "earliest")), by_part(offsets(adm, tps, "latest"))
    if a.to:
        target = dict(a.to)
    else:                                                            # после даты пусто — конец раздела
        target = {p: o if o >= 0 else hi[p] for p, o in by_part(offsets(adm, tps, a.to_time)).items()}
    state = adm.describe_consumer_groups([a.group])[a.group].result(timeout=TIMEOUT).state.name
    cur = current()
    if not a.to:
        target = {p: o for p, o in target.items() if p in cur}
        if not target:
            raise SystemExit(f"у группы {a.group} нет позиций по {a.topic}: имя с ошибкой или потребитель хранит их у себя")
    plan = plan_shift(cur, lo, hi, target, a.allow_skip)
    if not plan:
        print("сдвигать нечего: группа уже там")
        return 0
    for p, new in plan.items():
        old = cur.get(p)
        print(f"[{p}] {old} -> {new}: " + ("позиции не было" if old is None else
                                           f"перечитает {old - new}" if new < old else f"ПРОПУСТИТ {new - old}"))
    print(f"-- это план, ничего не записано (группа сейчас {state})")
    return 0


def bounded_int(value: str, low: int, high: int) -> int:
    try:
        n = int(value)
    except ValueError:
        n = low - 1
    if not low <= n <= high:
        raise argparse.ArgumentTypeError(f"требуется целое число от {low} до {high}")
    return n


def build_parser():
    ap = argparse.ArgumentParser(prog="kafka_look", description=__doc__.split("\n")[0])
    ap.add_argument("--env", default="test", help="контур из KAFKA_CONTOURS_CONFIG (по умолчанию test)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("topics", "subjects", "groups", "rate"):
        s = sub.add_parser(name)
        s.add_argument("mask", nargs="?")
        if name == "groups":
            s.add_argument("--all", action="store_true", help="и топики без отставания")
        if name == "rate":
            s.add_argument("--seconds", type=int, default=60)
    sub.add_parser("info").add_argument("topic")
    sub.add_parser("schema").add_argument("what")
    s = sub.add_parser("group")
    s.add_argument("group")
    s.add_argument("topic")
    s = sub.add_parser("read")
    s.add_argument("topic")
    where = s.add_mutually_exclusive_group()
    where.add_argument("--last", type=lambda v: bounded_int(v, 1, MAX_READ_SCANS), default=5, help="на каждый раздел")
    where.add_argument("--from", dest="from_", type=parse_when)
    where.add_argument("--offset", type=parse_po)
    s.add_argument("--to", type=parse_when)
    s.add_argument("--partition", type=lambda v: bounded_int(v, 0, 2**31 - 1))
    s.add_argument("--key")
    s.add_argument("--grep", help="подстрока в ключе, теле или заголовках")
    s.add_argument("--limit", type=lambda v: bounded_int(v, 1, MAX_READ_SCANS), default=50)
    s.add_argument("--timeout", type=lambda v: bounded_int(v, 1, 300), default=120,
                   help="бюджет чтения в секундах, 1–300")
    s.add_argument("--meta", action="store_true", help="без ключей, заголовков и тел")
    s.add_argument("--out", help="новый приватный файл JSON Lines (POSIX)")
    s = sub.add_parser("shift")
    s.add_argument("group")
    s.add_argument("topic")
    where = s.add_mutually_exclusive_group(required=True)
    where.add_argument("--to-time", type=parse_when)
    where.add_argument("--to", type=parse_po, action="append")
    s.add_argument("--apply", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--prod", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--allow-skip", action="store_true", help="включить сдвиг вперёд в план")
    return ap


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "shift":
        require_plan_only(a)
    import kafka_msg  # noqa: F401  (загрузка .env только для команд наблюдения)
    contour = load_contour(a.env)
    print(f"-- выбран {'боевой' if contour['prod'] else 'небоевой'} контур", file=sys.stderr)
    from confluent_kafka import KafkaException
    try:
        return globals()["cmd_" + a.cmd](contour, a) or 0
    except (KafkaException, OSError, ValueError, ReadError):
        raise SystemExit("операция прервана: не удалось завершить запрос или обработать данные") from None


if __name__ == "__main__":
    sys.exit(main())
