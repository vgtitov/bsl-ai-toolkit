# DISCIPLINE_ALLOW_TEST_EDIT: red-тест версии/совместимости + версия платформы из пути
"""Фиксация версии применения: чтение CompatibilityMode / расширения / версии
конфигурации из Configuration.xml и сверка с ожидаемым (предупреждения)."""
from pathlib import Path

from onec_metadata.version_info import (
    VersionInfo,
    read_config_version_info,
    compare_expected,
    platform_version_from_bin,
)

FIX = Path(__file__).parent / "fixtures"


def test_read_config_version_info():
    info = read_config_version_info(FIX / "Configuration.xml")
    assert info.config_version == "1.2.3.4"
    assert info.compatibility_mode == "Version8_3_17"
    assert info.extension_compatibility_mode == "Version8_3_25"
    assert info.interface_compatibility_mode == "TaxiEnableVersion8_2"


def test_read_accepts_dump_dir():
    # передан каталог дампа — берём Configuration.xml внутри
    info = read_config_version_info(FIX)
    assert info.compatibility_mode == "Version8_3_17"


def test_compare_no_expected_is_empty():
    info = read_config_version_info(FIX / "Configuration.xml")
    assert compare_expected(info, {}) == []


def test_compare_match_is_empty():
    info = read_config_version_info(FIX / "Configuration.xml")
    warnings = compare_expected(info, {
        "compatibility_mode": "Version8_3_17",
        "extension_compatibility_mode": "Version8_3_25",
    })
    assert warnings == []


def test_compare_mismatch_warns():
    info = read_config_version_info(FIX / "Configuration.xml")
    warnings = compare_expected(info, {
        "compatibility_mode": "Version8_3_20",
    })
    assert len(warnings) == 1
    assert "compatibility_mode" in warnings[0]
    assert "Version8_3_20" in warnings[0]
    assert "Version8_3_17" in warnings[0]


def test_version_info_summary_line():
    info = VersionInfo(
        config_version="1.2.3.4",
        compatibility_mode="Version8_3_17",
        extension_compatibility_mode="Version8_3_25",
        interface_compatibility_mode="TaxiEnableVersion8_2",
    )
    line = info.summary()
    assert "Version8_3_17" in line
    assert "Version8_3_25" in line
    assert "1.2.3.4" in line


# DISCIPLINE_ALLOW_TEST_EDIT: тесты платформы из пути + аудит применения
def test_audit_records_and_no_warnings_on_match():
    from onec_metadata.version_info import audit
    a = audit(FIX, bin_path=r"C:\Program Files\1cv8\8.3.25.1445\bin\1cv8.exe",
              expected={"compatibility_mode": "Version8_3_17"})
    assert a.platform_version == "8.3.25.1445"
    assert a.info.compatibility_mode == "Version8_3_17"
    assert a.warnings == []
    rep = a.report()
    assert "8.3.25.1445" in rep and "Version8_3_17" in rep


def test_audit_warns_on_mismatch_but_returns():
    from onec_metadata.version_info import audit
    a = audit(FIX, expected={"compatibility_mode": "Version8_3_22"})
    assert len(a.warnings) == 1
    assert "[!]" in a.report()


def test_platform_version_from_bin_windows():
    assert platform_version_from_bin(
        r"C:\Program Files\1cv8\8.3.25.1445\bin\1cv8.exe") == "8.3.25.1445"


def test_platform_version_from_bin_posix():
    assert platform_version_from_bin(
        "/opt/1cv8/x86_64/8.3.23.2040/1cv8") == "8.3.23.2040"


def test_platform_version_from_bin_absent():
    assert platform_version_from_bin("/usr/local/bin/1cv8") is None
    assert platform_version_from_bin("") is None


def test_evidence_keeps_format_compatibility_and_binary_hint_separate(tmp_path):
    from onec_metadata.formats.detect import SourceFormat
    from onec_metadata.version_info import RuntimeCheck, audit

    for version in ("2.17", "2.20", "2.22"):
        conf = tmp_path / "Configuration.xml"
        conf.write_bytes((FIX / "Configuration.xml").read_bytes().replace(
            b'version="2.18"', f'version="{version}"'.encode()))
        before = conf.read_bytes()
        audit_result = audit(conf, bin_path=r"C:\1cv8\8.3.27.2214\bin\1cv8.exe")
        evidence = audit_result.evidence
        assert evidence.source_format is SourceFormat.CONFIGURATOR
        assert evidence.format_version == version
        assert evidence.designer_build_hint == "8.3.27.2214"
        assert evidence.designer_build_verified is None
        assert evidence.export is RuntimeCheck.NOT_RUN and evidence.import_ is RuntimeCheck.NOT_RUN
        assert audit_result.info.compatibility_mode == "Version8_3_17"
        assert "формат=CONFIGURATOR " + version in audit_result.report(include_evidence=True)
        assert "формат=" not in audit_result.report()
        assert conf.read_bytes() == before


def test_evidence_uses_namespace_for_edt_and_never_uses_config_version(tmp_path):
    from onec_metadata.formats.detect import SourceFormat
    from onec_metadata.version_info import audit

    conf = tmp_path / "Configuration.mdo"
    conf.write_text(
        '<mdclass:Configuration xmlns:mdclass="http://g5.1c.ru/v8/dt/metadata/mdclass">'
        '<version>1.2.3.4</version><compatibilityMode>8.3.27</compatibilityMode>'
        '</mdclass:Configuration>', encoding="utf-8")
    a = audit(conf.parent)
    assert a.info.config_version == "1.2.3.4" and a.info.compatibility_mode == "8.3.27"
    assert a.evidence.source_format is SourceFormat.EDT
    assert a.evidence.format_version is None


def test_unknown_evidence_from_wrong_namespace_or_malformed_version(tmp_path):
    from onec_metadata.formats.detect import SourceFormat
    from onec_metadata.version_info import audit

    conf = tmp_path / "Configuration.xml"
    conf.write_text('<MetaDataObject xmlns="urn:other" version="2.20"><Configuration/>'
                    '</MetaDataObject>', encoding="utf-8")
    assert audit(conf).evidence.source_format is None
    assert audit(conf).evidence.format_version is None
    conf.write_text('<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" version="unknown">'
                    '<Configuration/></MetaDataObject>', encoding="utf-8")
    assert audit(conf).evidence.source_format is SourceFormat.CONFIGURATOR
    assert audit(conf).evidence.format_version is None



def test_audit_default_report_has_exact_previous_shape():
    from onec_metadata.version_info import audit

    a = audit(FIX, bin_path="/opt/1cv8/8.3.25.1445/1cv8",
              expected={"compatibility_mode": "Version8_3_22"})
    old = (
        "[версия применения] платформа 8.3.25.1445; конфигурация 1.2.3.4; "
        "совместимость Version8_3_17; совместимость расширений Version8_3_25; "
        "интерфейс TaxiEnableVersion8_2\n"
        "[!] Расхождение версии: compatibility_mode = 'Version8_3_17', ожидалось 'Version8_3_22'")
    assert a.report() == old
    assert a.report(include_evidence=True).startswith(old + "\n[доказательства]")
