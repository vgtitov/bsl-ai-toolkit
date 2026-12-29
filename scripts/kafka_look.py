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
  shift <группа> <топик> --to-time ДАТА | --to P:O [--to P:O]   переставить позицию группы (ПИШЕТ, см. ниже)

Чтение не вступает в группы и не фиксирует смещений: рабочий обмен его не замечает. В контуре с `prod = true` тела
сообщений на экран не выводятся (там персональные данные), только в файл по --out.

`shift` без --apply лишь показывает план. С --apply пишет, если группа пуста (потребители остановлены). Для контура
`prod = true` нужен ещё --prod, для сдвига вперёд --allow-skip: пропущенные сообщения группа не прочтёт никогда.
Потребителю, который хранит позицию у себя, а не в группе (assign), shift не поможет.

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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kafka_msg as km  # noqa: E402  (реестр схем, разбор AVRO, загрузка .env)

TIMEOUT = 30


# ---------- контур ----------

def load_contour(name: str) -> dict:
    path = os.environ.get("KAFKA_CONTOURS_CONFIG")
    if not path:
        raise SystemExit("нет KAFKA_CONTOURS_CONFIG (TOML с контурами Kafka) в .env/env")
    try:
        config = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise SystemExit(f"KAFKA_CONTOURS_CONFIG: {e}")
    if name not in config:
        raise SystemExit(f"нет контура [{name}] в {path}; есть: {', '.join(config)}")
    c = config[name]
    options = {}
    for key, value in (c.get("options") or {}).items():
        if isinstance(value, str):
            for var in re.findall(r"\$\{(\w+)\}", value):
                if not os.environ.get(var):
                    raise SystemExit(f"контур {name}: не задана переменная {var} (.env/env) для {key}")
                value = value.replace("${%s}" % var, os.environ[var])
            if key.endswith(".location") and not Path(value).is_file():
                raise SystemExit(f"контур {name}: нет файла {value} ({key})")
        options[key] = value
    # не указано — считаем боевым: ошибка в настройке не должна снимать защиту
    return {"conf": {"bootstrap.servers": c["brokers"], **options}, "registry": c.get("registry"),
            "prod": c.get("prod", True) is not False}


def consumer(conf):
    from confluent_kafka import Consumer
    # group.id клиент требует всегда; в режиме assign в группу не вступаем и ничего не фиксируем
    return Consumer({**conf, "group.id": "kafka-look-noncommit", "enable.auto.commit": False,
                     "enable.auto.offset.store": False, "auto.offset.reset": "earliest", "log_level": 2})


def admin(conf):
    from confluent_kafka.admin import AdminClient
    return AdminClient({**conf, "log_level": 2})


def partitions(adm, topic):
    # полный список, а не list_topics(topic): запрос по имени СОЗДАЁТ топик, если на брокере включено автосоздание
    t = adm.list_topics(timeout=TIMEOUT).topics.get(topic)
    if t is None or t.error is not None:
        raise SystemExit(f"топик {topic} не найден или нет доступа")
    return sorted(t.partitions)


def offsets(adm, tps, spec) -> dict:
    """{(топик, раздел): смещение} одним запросом; spec — 'latest', 'earliest' или время в мс."""
    from confluent_kafka import TopicPartition
    from confluent_kafka.admin import OffsetSpec
    s = OffsetSpec.for_timestamp(spec) if isinstance(spec, int) else getattr(OffsetSpec, spec)()
    if not tps:
        return {}
    done = adm.list_offsets({TopicPartition(t, p): s for t, p in tps}, request_timeout=TIMEOUT)
    return {(tp.topic, tp.partition): f.result().offset for tp, f in done.items()}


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
        except Exception as e:                       # нет прав на одну группу — остальные показываем
            print(f"{g}: ошибка {str(e)[:120]}")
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


class Decoder:
    def __init__(self, url):
        self.reg, self.cache = km.Registry(url) if url else None, {}

    def __call__(self, raw):
        """(значение, id схемы): Confluent AVRO по реестру, иначе JSON или текст как есть."""
        if raw is None:
            return None, None
        if len(raw) >= 5 and raw[0] == 0:
            sid = int.from_bytes(raw[1:5], "big")
            try:
                if sid not in self.cache:
                    self.cache[sid] = km.parse_schema(self.reg.by_id(sid))
                return km.decode(self.cache[sid], raw[5:])[0], sid
            except (Exception, SystemExit) as e:
                return f"<не разобрано по схеме {sid}: {type(e).__name__}>", sid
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


def cmd_read(c, a):
    from confluent_kafka import TopicPartition
    adm, decode = admin(c["conf"]), Decoder(c["registry"])
    parts = [a.offset[0]] if a.offset else partitions(adm, a.topic) if a.partition is None else [a.partition]
    tps = [(a.topic, p) for p in parts]
    lo, hi = offsets(adm, tps, "earliest"), offsets(adm, tps, "latest")
    by_time = offsets(adm, tps, a.from_) if a.from_ else {}
    start, stop = {}, {}
    for tp in tps:
        o = a.offset[1] if a.offset else by_time.get(tp, 0) if a.from_ else hi[tp] - a.last
        if o < 0 and a.from_:
            continue                                                 # после этой даты сообщений нет
        o = max(o, lo[tp])
        if o < hi[tp]:
            start[tp[1]], stop[tp[1]] = o, hi[tp]                     # до конца на момент старта, новое не ждём
    cons = consumer(c["conf"])
    cons.assign([TopicPartition(a.topic, p, o) for p, o in start.items()])
    show_body = not (a.meta or a.out or c["prod"])
    out = open(a.out, "w", encoding="utf-8") if a.out else None
    seen = shown = 0
    deadline = time.time() + a.timeout
    try:
        while stop and shown < a.limit and time.time() < deadline:
            m = cons.poll(1.0)
            if m is None:
                continue
            if m.error():
                print(f"ошибка: {m.error()}", file=sys.stderr)
                continue
            p, when = m.partition(), m.timestamp()[1]
            if p not in stop:
                continue
            late = a.to and when > a.to
            if late or m.offset() >= stop[p] - 1:
                del stop[p]
            if late:
                continue
            seen += 1
            key = decode(m.key())[0]
            if a.key is not None and str(key) != a.key:
                continue
            raw = m.value() or b""
            body, sid = decode(raw) if show_body or out or a.grep else \
                (None, int.from_bytes(raw[1:5], "big") if len(raw) >= 5 and raw[0] == 0 else None)
            heads = {k: v.decode("utf-8", "replace") if v else None for k, v in m.headers() or []}
            if a.grep and a.grep.lower() not in (dumps(key) + dumps(body) + dumps(heads)).lower():
                continue
            shown += 1
            rec = {"partition": p, "offset": m.offset(), "time": ts(when), "key": key, "schema_id": sid,
                   "size": len(raw), "headers": heads}
            if out:
                out.write(dumps({**rec, "value": body}) + "\n")
            print(dumps({**rec, "value": body} if show_body else rec))
    finally:
        cons.close()
        if out:
            out.close()
    print(f"-- просмотрено {seen}, выведено {shown}"
          + (", не досмотрено: предел --limit или --timeout" if stop else "") + (f", тела в {a.out}" if a.out else "")
          + ("; боевой контур, тела только по --out" if c["prod"] and not (a.out or a.meta) else ""), file=sys.stderr)


def cmd_subjects(c, a):
    names = sorted(s for s in km._get_json(km.Registry(c["registry"]).url + "/subjects") if (a.mask or "").lower() in s.lower())
    print(*names, f"-- субъектов: {len(names)}", sep="\n")


def cmd_schema(c, a):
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


def cmd_shift(c, a):
    from confluent_kafka import ConsumerGroupTopicPartitions, TopicPartition
    if a.apply and c["prod"] and not a.prod:
        raise SystemExit(f"контур {a.env} боевой: запись только с --prod и по прямому разрешению человека")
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
    deadline = time.time() + a.wait * 60
    while True:
        state = adm.describe_consumer_groups([a.group])[a.group].result(timeout=TIMEOUT).state.name
        if not a.apply or state in ("EMPTY", "DEAD"):
            break
        if time.time() >= deadline:
            raise SystemExit(f"группа {a.group}: {state}, а нужна пустая — останови потребителей (--wait МИНУТ — подождать)")
        time.sleep(5)
    cur = current()                                                  # после ожидания: позиция могла уйти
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
    back = " ".join(f"--to {p}:{cur[p]}" for p in plan if p in cur)
    if back:
        print(f"вернуть как было: shift {a.group} {a.topic} {back} --allow-skip")
    if not a.apply:
        print(f"-- это план, ничего не записано (группа сейчас {state}); записать — --apply")
        return 0
    adm.alter_consumer_group_offsets([ConsumerGroupTopicPartitions(
        a.group, [TopicPartition(a.topic, p, o) for p, o in plan.items()])])[a.group].result(timeout=TIMEOUT)
    now = current()
    wrong = {p: now.get(p) for p, o in plan.items() if now.get(p) != o}
    print(f"-- НЕ СОШЛОСЬ после записи: {wrong}" if wrong else f"-- записано и перечитано: разделов {len(plan)}")
    return 1 if wrong else 0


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
    where.add_argument("--last", type=int, default=5, help="на каждый раздел")
    where.add_argument("--from", dest="from_", type=parse_when)
    where.add_argument("--offset", type=parse_po)
    s.add_argument("--to", type=parse_when)
    s.add_argument("--partition", type=int)
    s.add_argument("--key")
    s.add_argument("--grep", help="подстрока в ключе, теле или заголовках")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--timeout", type=int, default=120, help="секунд на весь просмотр")
    s.add_argument("--meta", action="store_true", help="без тел")
    s.add_argument("--out", help="тела — в файл JSON Lines")
    s = sub.add_parser("shift")
    s.add_argument("group")
    s.add_argument("topic")
    where = s.add_mutually_exclusive_group(required=True)
    where.add_argument("--to-time", type=parse_when)
    where.add_argument("--to", type=parse_po, action="append")
    s.add_argument("--wait", type=float, default=0, help="минут ждать, пока группа опустеет")
    for flag in ("--apply", "--prod", "--allow-skip"):
        s.add_argument(flag, action="store_true")
    return ap


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    contour = load_contour(a.env)
    print(f"-- контур {a.env}{' (боевой)' if contour['prod'] else ''}", file=sys.stderr)
    from confluent_kafka import KafkaException
    try:
        return globals()["cmd_" + a.cmd](contour, a) or 0
    except (KafkaException, OSError) as e:                            # нет сети, прав, субъекта в реестре
        raise SystemExit(f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    sys.exit(main())
