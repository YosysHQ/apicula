"""Compare Apicula with the vendor on random primitive configurations
(tools/tiled_fuzzer.py), one test per device and primitive.

    GOWINHOME=... pytest tests/test_fuzz.py --device GW1N-9C [--fuzz-jobs 4] -rxX

Without --device, nothing runs. One fuzzer run per device makes all its
designs; the tests read its results. Failures are logged with the differing
fuses; the full reports are in --fuzz-out. Known bugs are in KNOWN, with the
evidence in doc/agent/tiled-fuzzer.md. Cases the vendor rejects for the
harness or the netlist (invalid) are a generator limit, not a failure;
settings it rejects as illegal must make the Apicula flow fail too.
"""
import functools
import os
import re
import sys
import warnings

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import primitive_strategies as ps  # noqa: E402
import tiled_fuzzer  # noqa: E402


def any_params(p):
    """The trigger is not narrowed down yet: every case of the primitive."""
    return True


ALL = '.*'

IO_ATTRS = ('I/O attributes: DRIVE/OPENDRAIN, ODMUX and PULLMODE rows differ; attribute values the vendor calls '
            'illegal for the IO_TYPE (CT1108) are packed')


def bank_buffers(p):
    """The buffers of an IO_BANK case: [(primitive, {attribute: value})]."""
    return [(prim, {k[len(n) + 1:]: v for k, v in p.items() if k.startswith(n + '_')})
            for n, prim in p.items() if re.fullmatch(r'IO\d', n)]


# Known bugs, each the region of inputs that triggers it, in the shape of
# primitive_strategies.RULES: (primitive regex, device regex, predicate, reason).
# The primitive regex must match the whole name, the device regex its start.
# The predicate sees the case's parameters as Verilog literals, omitted ones at
# their primitive.xml default. A failing case no entry matches fails the test,
# even if its primitive has other known bugs; a passing case an entry matches
# is reported as a warning, so stale entries show up.
KNOWN = [
    # Apicula
    ('IBUF|OBUF|TBUF|IOBUF', ALL, any_params,
     IO_ATTRS + '; unused-I/O bank fuses differ; SSTL/HSTL inputs decode as outputs; one IO_TYPE per bank, where '
     'the vendor allows any standard of one voltage'),
    ('IO_BANK', ALL, lambda p: len({a['IO_TYPE'] for _, a in bank_buffers(p) if 'IO_TYPE' in a}) > 1,
     'one IO_TYPE per bank: gowin_pack stops with "IO_TYPE conflict" on standards the vendor accepts together'),
    ('IO_BANK', 'GW1N',
     lambda p: any(prim != 'IBUF' and not {'DRIVE', 'IO_TYPE'} & set(a) for prim, a in bank_buffers(p)),
     'an output without DRIVE or IO_TYPE: gowin_pack drives 8, the vendor the default IO_TYPE\'s default drive '
     '(initialPioAttribute @0x1c32ea8, read from code; the per-device values are inferred); the DRIVE/OPENDRAIN '
     'rows differ on GW1N-9C'),
    ('IO_BANK', ALL, lambda p: any(set(a) - {'IO_TYPE'} for _, a in bank_buffers(p)), IO_ATTRS),
    ('IO_BANK', 'GW5A', any_params,
     'GW5A I/O: outputs differ in the IOB PULLMODE, SLEWRATE and IOB_UNKNOWN67 rows, inputs in the HYSTERESIS '
     'rows, at some sites (replayed on GW5A-25A with LVCMOS33 buffers)'),
    ('(TLVDS|ELVDS)_(IBUF|OBUF|TBUF|IOBUF)', ALL, any_params,
     'differential I/O: placement on true LVDS pins; the unpacker reads TLVDS_OBUF/IOBUF as TLVDS_TBUF; '
     'TLVDS_TBUF IOB TSMUX/ODMUX rows; ELVDS IOB DRIVE/OPENDRAIN rows; TLVDS_IBUF/ELVDS_IBUF bank rows; bank rows of '
     'standards other than LVDS25, as on master (TLVDS RSDS/MINILVDS IO_TYPE=…&DIFFDRIVE=2.0, TLVDS LVPECL33 '
     '…&BANK_VCCIO=2.5, ELVDS SSTL*D/LVPECL33E IO_TYPE=BLVDS25&IO_BANK); GW5A rows'),
    ('IDDR|IDDRC|ODDR|ODDRC', ALL, any_params,
     'I/O logic: IDDR/IDDRC and ODDR/ODDRC unpack as each other; ODDR OUTMODE; on GW5A-25A, FCLKSEL, IOB and '
     'HCLK TO_IHCLK rows'),
    ('IOB_IREG|IOB_OREG|IOB_IOREG', 'GW5A', any_params,
     '#687: with a flip-flop packed into I/O logic, the IOB PULLMODE, SLEWRATE, IOB_UNKNOWN67 (INCKSELMUX) and '
     'input IO_TYPE/HYSTERESIS/PADDI rows differ on its pad and on the harness inputs (as in the GW5A IO_BANK '
     'entry), and cases near the top-left bank also differ in undecoded corner-tile R1C1 bits, unchanged by the '
     '#668 fix; the IOLOGIC rows match on GW5A-25A'),
    ('IODELAY', ALL, any_params,
     'IODELAY unpacks to no cell; on GW5A-25A (placed since nextpnr#1923) it lacks the INDEL/IDEL rows and sets '
     'LSR mux rows the vendor leaves off'),
    ('IDES4|IDES8|IDES10|IDES16|OSER16|IVIDEO|OVIDEO', 'GW5A', any_params,
     'GW5A I/O logic: FCLKSEL, IOB and HCLK TO_IHCLK rows; IDES8 (INMODE reads as UNK76), IDES10 and IVIDEO '
     'unpack to no cell; nextpnr cannot place IDES16/OSER16 on the pins the harness chose'),
    ('OSER4|OSER8|OSER10', 'GW5A', any_params,
     'GW5A OSER: FCLKSEL, IOB PULLMODE/SLEWRATE and HCLK TO_IHCLK rows'),
    ('ALU', ALL, any_params,
     'constant CIN: Apicula adds a head ALU where the vendor folds it into the LUTs; ALU_MODE=5'),
    ('ALU54D', 'GW1N|GW2A', any_params,
     'DSP: input register muxes (AIRMUX/BIRMUX, IRMATCH), pre-adder rows (PRAD_MUXA1, PRAD_FBB1); not in the '
     'parameters: on GW2A-18C it shares a DSP block, and the same differing bits, with a MULT18X18'),
    ('MULTALU36X18', 'GW2A', any_params,
     'DSP: not in the parameters: on GW2A-18C it shares a DSP block with a PADD18 and gets the same pre-adder '
     'and IRMATCH rows (PRAD_MUXA1, PRAD_FBB1, IRMATCH); the same case passes in another block of the same run'),
    ('MULTALU18X18', ALL, any_params,
     'DSP: input register muxes (AIRMUX/BIRMUX, IRMATCH), RSTGEN*MUX_REGC0 rows; gowin_pack stops with '
     'KeyError CLK_BSIGN12'),
    ('MULTALU18X18|MULTADDALU18X18', ALL, any_params,
     'DSP: the vendor and Apicula configure different pairs of the macro (vendor PRAD0 rows, Apicula PRAD1, '
     'AIRMUX/BIRMUX, IREG1B); the harness pins only the macro (DSP_R<row>[n][A])'),
    ('MULT12X12|MULT27X36|MULTADDALU12X12|MULTALU27X18', ALL, any_params,
     'GW5A DSP: MULT_RESET_MODE, CASO, CE muxes, PRELOAD_BIT, DYN_P_ADDSUB rows; omitted ACC_SEL and C_SEL '
     'pack no row'),
    ('SDPB|SDPX9B', 'GW5A', lambda p: p['BIT_WIDTH_1'] in ('32', '36') and p['BIT_WIDTH_0'] != p['BIT_WIDTH_1'],
     'GW5A BSRAM: with a 32/36-bit read port and a narrower write port, Apicula sets DBLWB=X36, the vendor does '
     'not'),
    ('SDPB|SDPX9B', 'GW5A-25A', lambda p: p['BIT_WIDTH_0'] in ('32', '36') and p['BIT_WIDTH_1'] != p['BIT_WIDTH_0'],
     'nextpnr rejects BIT_WIDTH_0 of 32/36 with a different BIT_WIDTH_1'),
    ('DPB|DPX9B', ALL,
     lambda p: p['BIT_WIDTH_0'] != p['BIT_WIDTH_1'] and {'16', '18'} & {p['BIT_WIDTH_0'], p['BIT_WIDTH_1']},
     'BSRAM: with mixed port widths Apicula enables the byte enables (BELB/BEHB) of the 16/18-bit port, the '
     'vendor does not'),
    ('rPLL', ALL, any_params, 'rPLL: FBSEL on GW2A; the unpacker does not invert several parameters'),
    ('PLLA', ALL, any_params, 'GW5A PLLA: phase/duty, charge pump, loop filter, KVCO, ODIV rows'),
    ('OSCA', ALL, any_params, 'GW5A OSCA: FREQ_DIV=3 rejected; unpacked as OSC'),
    ('TLVDS_IBUF_ADC', ALL, any_params, 'gowin_pack rejects the ADC bus of the pins the vendor chose'),
    ('I3C_IOBUF', ALL, any_params, 'I3C: DRIVE/OPENDRAIN rows; nextpnr: pin not I3C capable on GW5A'),
    ('MIPI_OBUF', ALL, any_params, 'MIPI: the IOB IO_TYPE rows differ from the vendor\'s'),
    # nextpnr
    ('ROM16', ALL, any_params, 'nextpnr: ROM16 becomes a LUT'),
    ('SDP|DP|ROM|DPX9|SDPX9|ROMX9', ALL, any_params, 'nextpnr: unsupported BSRAM type, or bel type mismatch'),
    ('PLL|BUFS|RAM16S1|RAM16S2|RAM16S4|LUT5|LUT6|LUT7|LUT8|MUX2|IDES14|IDES32|OSER14|DDRDLL|DHCE|DCE|OTP|SAMB|'
     'CMSERA|IBUF_R|IOBUF_R|ELVDS_IBUF_R|ELVDS_IOBUF_R|ELVDS_IBUF_MIPI|MIPI_IBUF_HS|MIPI_IBUF_LP', ALL, any_params,
     'nextpnr has no cell or bel for it'),
    ('MIPI_IBUF|MIPI_OBUF_A|MIPI_CPHY_IBUF|MIPI_CPHY_OBUF', ALL, any_params,
     'nextpnr rejects the pins the vendor chose'),
    ('DCS', 'GW5A', any_params, 'GW5A: nextpnr crashes routing DCS inputs from pins'),
    ('DQS|DLLDLY', ALL, any_params, 'needs a DLL, which Yosys lacks (GW1N/GW2A) or nextpnr cannot place (GW5A)'),
    ('INV', ALL, any_params, 'nextpnr makes a LUT of it; the vendor removes it'),
    ('FLASH608K', ALL, any_params, 'nextpnr adds LUTs and flip-flops around user flash'),
    # Yosys' cell library
    ('rROM|rROMX9|rSDP|rSDPX9|IODELAYA|IODELAYC|DLL|DCC|ADC_DB|MUX4|MUX8|MUX16|MUX32', ALL, any_params,
     'no Yosys cell definition'),
]

# fuse differences in tiles no case owns, and designs that fail although each
# of their cases passes alone
BROKEN_UNATTRIBUTED = ('I/O bank and GW5A I/O row fuses of unused pins; HCLK BRGMUX*_BRGOUT rows '
                       '(GW1N-9C, GW2A-18C, GW2A-18; inferred: from the harness clock)')
BROKEN_COMBINATIONS = ('nextpnr: two DSP cases in one block (more than 4 RESET networks, or two nets on one '
                       'source wire); an I/O logic pin already taken by another case\'s buffer; gowin_pack: one '
                       'IO_TYPE per bank (PCI33 next to LVCMOS33)')

# Cases the generator does not reach, from bug reports: (device, primitive,
# params, pads, issue, status). pads are pin names or numbers, None for the
# first site of the primitive's kind. Each runs in a design of its own; the
# vendor decides what is right. status is the one the case gets: ok or
# rejected (both flows reject it) for a case that must pass, else the failing
# status the issue explains, which xfails. Any other status fails; a known
# failure that passes is reported as a warning, so stale entries show up.
PLL_ODIV3 = {'FCLKIN': '"27"', 'IDIV_SEL': '0', 'FBDIV_SEL': '9', 'ODIV_SEL': '3'}
BANK_LVCMOS33 = {'IO0': 'OBUF', 'IO0_IO_TYPE': 'LVCMOS33', 'IO1': 'IBUF', 'IO1_IO_TYPE': 'LVCMOS33',
                 'IO2': 'IOBUF', 'IO2_IO_TYPE': 'LVCMOS33'}
PINNED = [
    # ODIV_SEL is 2, 4, 8, ... 128 in primitive.xml; the vendor rejects 3 (PA1002)
    ('GW1N-9C', 'rPLL', PLL_ODIV3, None, 'illegal-ODIV_SEL', 'rejected'),
    ('GW2A-18C', 'rPLL', PLL_ODIV3, None, 'illegal-ODIV_SEL', 'rejected'),
    # pin 80 is in bank 3, wired to the in-package PSRAM (SiP-locked)
    ('GW1N-9C', 'IBUF', {'IO_TYPE': 'LVCMOS33'}, ['80'], '#622', 'mismatch'),
    ('GW1N-9C', 'OBUF', {'IO_TYPE': 'LVCMOS33'}, ['80'], '#622', 'accepted'),
    # pin 15 of the report (Tang Nano 20K LED); the vendor rejects both (CT1108)
    ('GW2A-18C', 'OBUF', {'BANK_VCCIO': '3.3', 'PULL_MODE': 'UP', 'DRIVE': '8'}, ['IOL47A'], '#433', 'rejected'),
    ('GW2A-18C', 'OBUF', {'IO_TYPE': 'LVCMOS33', 'BANK_VCCIO': '1.8', 'PULL_MODE': 'UP', 'DRIVE': '8'},
     ['IOL47A'], '#433', 'rejected'),
    # the reporter's working variant: the vendor's default IO_TYPE is LVCMOS18, which fits 1.8
    ('GW2A-18C', 'OBUF', {'BANK_VCCIO': '1.8', 'PULL_MODE': 'UP', 'DRIVE': '8'}, ['IOL47A'], '#433', 'ok'),
    ('GW1N-9C', 'OBUF', {'BANK_VCCIO': '1.8', 'PULL_MODE': 'UP', 'DRIVE': '8'}, ['26'], '#433', 'ok'),
    # the default IO_TYPE is LVCMOS33 on GW5A; at G10 the IOB rows agree (elsewhere SLEWRATE may differ)
    ('GW5A-25A', 'OBUF', {}, ['G10'], '#433', 'ok'),
    # buffers that share one explicit IO_TYPE and set nothing else must pass; the draw seldom gives them
    ('GW1N-9C', 'IO_BANK', BANK_LVCMOS33, None, 'shared-IO_TYPE', 'ok'),
    ('GW2A-18C', 'IO_BANK', BANK_LVCMOS33, None, 'shared-IO_TYPE', 'ok'),
    # a PADD alone in its block sits at pair 0, where the vendor sets neither the IRMATCH bypass nor
    # PRAD_FBB1; CI's two cases per primitive are too few to be sure of one there
    ('GW1N-9C', 'PADD9', {'SOREG': "1'b0"}, None, '#688', 'ok'),
    ('GW1N-9C', 'PADD18', {'SOREG': "1'b0"}, None, '#688', 'ok'),
    ('GW2A-18C', 'PADD9', {'SOREG': "1'b0"}, None, '#688', 'ok'),
    ('GW2A-18C', 'PADD18', {'SOREG': "1'b0"}, None, '#688', 'ok'),
    # with SOREG a PADD must sit at pair 1, which nextpnr ignored before nextpnr#1963 (the vendor then placed it
    # elsewhere, CT1094)
    ('GW1N-9C', 'PADD9', {'SOREG': "1'b1"}, None, '#688', 'ok'),
    ('GW1N-9C', 'PADD18', {'SOREG': "1'b1"}, None, '#688', 'ok'),
    ('GW2A-18C', 'PADD9', {'SOREG': "1'b1"}, None, '#688', 'ok'),
    ('GW2A-18C', 'PADD18', {'SOREG': "1'b1"}, None, '#688', 'ok'),
    # SSRAM on GW5A-25A is only accepted by the vendor with -enable_dsrm 1 (VLGPARSE::is5atSupportInst)
    ('GW5A-25A', 'RAM16SDP4', {}, None, 'enable_dsrm', 'ok'),
    ('GW5A-25A', 'RAM16SDP2', {}, None, 'enable_dsrm', 'ok'),
    ('GW5A-25A', 'RAM16SDP1', {}, None, 'enable_dsrm', 'ok'),
    # #534: X15Y0, in bank 0 with the harness clock input. The fuses equal the vendor's (bank VCCIO and the
    # bank's LVDS25 row); the unpacker reads the buffer as TLVDS_TBUF
    ('GW2A-18C', 'TLVDS_OBUF', {'IO_TYPE': 'LVDS25'}, ['C7', 'A7'], 'TLVDS-unpack', 'decode'),
    # ELVDS PULL_MODE on GW1N/GW2A: IOBUF defaults to UP and honours NONE/DOWN/KEEPER; OBUF/TBUF reject != NONE (CT1108)
    ('GW1N-9C', 'ELVDS_IOBUF', {'IO_TYPE': 'LVCMOS33D'}, ['77', '76'], 'elvds-pullmode', 'ok'),
    ('GW1N-9C', 'ELVDS_IOBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'NONE'}, ['77', '76'], 'elvds-pullmode', 'ok'),
    ('GW1N-9C', 'ELVDS_IOBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'DOWN'}, ['77', '76'], 'elvds-pullmode', 'ok'),
    ('GW1N-9C', 'ELVDS_IOBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'KEEPER'}, ['77', '76'], 'elvds-pullmode', 'ok'),
    ('GW1N-9C', 'ELVDS_OBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'UP'}, ['77', '76'], 'elvds-pullmode', 'rejected'),
    ('GW1N-9C', 'ELVDS_TBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'DOWN'}, ['77', '76'], 'elvds-pullmode', 'rejected'),
    ('GW2A-18C', 'ELVDS_IOBUF', {'IO_TYPE': 'LVCMOS33D'}, ['C3', 'C2'], 'elvds-pullmode', 'ok'),
    ('GW2A-18C', 'ELVDS_IOBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'NONE'}, ['C3', 'C2'], 'elvds-pullmode', 'ok'),
    ('GW2A-18C', 'ELVDS_IOBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'DOWN'}, ['C3', 'C2'], 'elvds-pullmode', 'ok'),
    ('GW2A-18C', 'ELVDS_IOBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'KEEPER'}, ['C3', 'C2'], 'elvds-pullmode', 'ok'),
    ('GW2A-18C', 'ELVDS_OBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'UP'}, ['C3', 'C2'], 'elvds-pullmode', 'rejected'),
    ('GW2A-18C', 'ELVDS_TBUF', {'IO_TYPE': 'LVCMOS33D', 'PULL_MODE': 'DOWN'}, ['C3', 'C2'], 'elvds-pullmode', 'rejected'),
]


@functools.cache
def primitives(device):
    return ps.Primitives(device, tiled_fuzzer.DEVICES[device][0])


def known(device, case):
    """Reasons of the KNOWN entries whose region holds `case`."""
    params = {**primitives(device).defaults(case['prim']), **case['params']}
    return [why for prim, dev, region, why in KNOWN
            if re.fullmatch(prim, case['prim']) and re.match(dev, device) and region(params)]


def pytest_generate_tests(metafunc):
    devices = metafunc.config.getoption('device')
    if 'prim' in metafunc.fixturenames:
        params = [(d, p) for d in devices for p in tiled_fuzzer.primitives(d)]
        metafunc.parametrize('device,prim', params, ids=[f'{d}-{p}' for d, p in params])
    elif 'pinned' in metafunc.fixturenames:
        params = [i for i, entry in enumerate(PINNED) if entry[0] in devices]
        ids = [f'{PINNED[i][0]}-{PINNED[i][4]}-{PINNED[i][1]}-{i}' for i in params]
        metafunc.parametrize('pinned', params, ids=ids)
    elif 'device' in metafunc.fixturenames:
        metafunc.parametrize('device', devices)


_runs = {}


@pytest.fixture
def run(request, device):
    """The fuzzer run of `device`, made once."""
    if device not in _runs:
        opt = request.config.getoption
        _runs[device] = tiled_fuzzer.fuzz(device, os.path.join(opt('fuzz_out'), device), opt('fuzz_count'),
                                          opt('fuzz_seed'), opt('fuzz_jobs'), log=lambda line: None,
                                          vendor_cache=opt('vendor_cache'))
    return _runs[device]


def test_primitive(run, device, prim):
    results = [r for r in run.cases if r['case']['prim'] == prim]
    if results and all(r['status'] == 'invalid' for r in results):
        pytest.skip('the vendor rejected every case: ' + '; '.join(results[0].get('why', []))[:200])
    for r in results:
        if r['status'] == 'ok' and (reasons := known(device, r['case'])):
            warnings.warn(f'{device} {prim} {r["case"]["params"]} passes; KNOWN: {reasons}')
    failures = run.failures(prim)
    unknown = [r for r in failures if not known(device, r['case'])]
    details = '\n'.join(tiled_fuzzer.describe_result(r) for r in unknown or failures)
    assert not unknown, f'{len(unknown)} of {len(results)} cases failed outside KNOWN:\n{details}'
    if failures:
        reasons = dict.fromkeys(why for r in failures for why in known(device, r['case']))
        pytest.xfail('\n'.join(reasons) + f'\n{details}')


def test_unattributed(run, device):
    details = '\n'.join(f'{design} {tile}: {bits[:3]}' for (design, tile), bits in run.unattributed.items())
    if run.unattributed:
        pytest.xfail(f'{BROKEN_UNATTRIBUTED}: {len(run.unattributed)} tiles\n{details}')


def test_combinations(run, device):
    failing = [c for c in run.combinations if c['alone_ok']]
    details = '\n'.join(f'{c["design"]}: {[x["prim"] for x in c["cases"]]}: {c["why"][:2]}' for c in failing)
    if failing:
        pytest.xfail(f'{BROKEN_COMBINATIONS}\n{details}')


_pinned_runs = {}


@functools.cache
def pinned_cases(device):
    """{index in PINNED: (case, site)} of the device's entries."""
    return {i: tiled_fuzzer.pinned_case(*entry[:4]) for i, entry in enumerate(PINNED) if entry[0] == device}


PASSING = ('ok', 'rejected')


def test_pinned(request, pinned):
    device, *_, issue, expected = PINNED[pinned]
    if device not in _pinned_runs:
        opt = request.config.getoption
        _pinned_runs[device] = tiled_fuzzer.fuzz(device, os.path.join(opt('fuzz_out'), f'{device}-pinned'),
                                                 jobs=opt('fuzz_jobs'), replay=list(pinned_cases(device).values()),
                                                 log=lambda line: None, vendor_cache=opt('vendor_cache'))
    case = pinned_cases(device)[pinned][0].to_json()
    r = next(r for r in _pinned_runs[device].cases if r['case'] == case)
    status, details = r['status'], tiled_fuzzer.describe_result(r)
    if status in PASSING and expected not in PASSING:
        warnings.warn(f'{device} {issue} pinned {r["case"]["prim"]} is {status}, PINNED expects {expected}')
        return
    assert status == expected, f'{issue}: {status}, PINNED expects {expected}\n{details}'
    if status not in PASSING:
        pytest.xfail(f'{issue}: {status}\n{details}')
