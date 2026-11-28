"""tests/samples/exe/burn_bundle.exe — a minimal WiX Burn bundle layout built on tests/samples/exe/tiny64.exe:
a ``.wixburn`` section (magic, version 2, bundle GUID, stub size, original signature offset/size, 2 cabinet
containers), the UX container (Burn manifest ``0`` + a ``u0`` payload), a placeholder "original signature" block,
and the attached container (``a0`` = tests/samples/msi/sample.msi, ``a1`` = a text file, ``a2`` = a CSV file that is only recognised under its manifest name). Cabinets from
tools/lzx_encode.py (LZX). Layout from the documented .wixburn section format (see src/a2t/formats/wixburn.py)."""
import os
import struct
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lzx_encode as E  # noqa: E402

S = os.path.join(HERE, "..", "tests", "samples")
pe = bytearray(open(os.path.join(S, "exe", "tiny64.exe"), "rb").read()[:4096])  # image only (drop its overlay)
lf = struct.unpack_from("<I", pe, 0x3C)[0]
ns, so = struct.unpack_from("<H", pe, lf + 6)[0], struct.unpack_from("<H", pe, lf + 20)[0]
st = lf + 24 + so
bundle = uuid.UUID("a2a2a2a2-0b0b-4c4c-8d8d-123456789abc")
msi = open(os.path.join(S, "msi", "sample.msi"), "rb").read()
readme = b"q0s sample bundle readme\r\n" * 20
prices = b"item,price\r\nq0editor,0\r\nq0player,0\r\n"  # CSV is only recognised by its extension
manifest = f"""\ufeff<?xml version="1.0" encoding="utf-8"?><BurnManifest xmlns="http://schemas.microsoft.com/wix/2008/Burn">
<RelatedBundle Id="{{{str(bundle).upper()}}}" Action="Upgrade" /><Variable Id="InstallFolder" Value="[ProgramFilesFolder]q0s" Type="string" />
<UX><Payload Id="BA" FilePath="q0sBA.txt" FileSize="11" Hash="0000000000000000000000000000000000000000" Packaging="embedded" SourcePath="u0" /></UX>
<Container Id="WixAttachedContainer" FileSize="0" Hash="" FilePath="burn_bundle.exe" AttachedIndex="1" Attached="yes" Primary="yes" />
<Payload Id="sample.msi" FilePath="sample.msi" FileSize="{len(msi)}" Hash="1111111111111111111111111111111111111111" Packaging="embedded" SourcePath="a0" Container="WixAttachedContainer" />
<Payload Id="readme" FilePath="docs\\readme.txt" FileSize="{len(readme)}" Hash="2222222222222222222222222222222222222222" Packaging="embedded" SourcePath="a1" Container="WixAttachedContainer" />
<Payload Id="prices" FilePath="data\\prices.csv" FileSize="{len(prices)}" Hash="4444444444444444444444444444444444444444" Packaging="embedded" SourcePath="a2" Container="WixAttachedContainer" />
<Payload Id="web" FilePath="extra.msi" FileSize="1000" Hash="3333333333333333333333333333333333333333" Packaging="external" DownloadUrl="https://example.invalid/extra.msi" />
<Registration Id="{{{str(bundle).upper()}}}" ExecutableName="burn_bundle.exe" PerMachine="no" Tag="" Version="1.2.3.0" ProviderKey="q0s.sample">
<Arp Register="yes" DisplayName="q0s Sample Bundle" DisplayVersion="1.2.3.0" Publisher="q0s" /></Registration>
<Chain><MsiPackage Id="SampleMsi" Cache="yes" Size="{len(msi)}" PerMachine="no" Vital="yes" ProductCode="{{11111111-2222-3333-4444-555555555555}}" Language="1049" Version="1.2.3" InstallCondition="NOT Installed"><PayloadRef Id="sample.msi" /></MsiPackage>
<ExePackage Id="Readme" Cache="no" Size="1" PerMachine="no" Vital="no" InstallArguments="/quiet"><PayloadRef Id="readme" /></ExePackage></Chain></BurnManifest>""".encode("utf-8")
ux = E.cab([("0", manifest), ("u0", b"q0s BA dll\n")])
att = E.cab([("a0", msi), ("a1", readme), ("a2", prices)])
stub = 4096 + 512
sig_off = (stub + len(ux) + 7) & ~7
sig = b"0\x82\x00\x3c" + b"\x5a" * 60  # placeholder for the engine's original signature (not parsed)
sec = struct.pack("<II", 0x00F14300, 2) + bundle.bytes_le + struct.pack("<6I", stub, 0, sig_off, len(sig), 1, 2)
sec += struct.pack("<2I", len(ux), len(att))
hdr = b".wixburn" + struct.pack("<IIIIIIHHI", len(sec), 0x5000, 512, 4096, 0, 0, 0, 0, 0x40000040)
pe[st + 40 * ns:st + 40 * ns + 40] = hdr
struct.pack_into("<H", pe, lf + 6, ns + 1)
struct.pack_into("<I", pe, lf + 24 + 56, 0x6000)  # SizeOfImage
struct.pack_into("<I", pe, lf + 24 + 64, 0)       # CheckSum (0 = not set)
out = bytes(pe) + sec.ljust(512, b"\0") + ux
out = out.ljust(sig_off, b"\0") + sig + att
open(os.path.join(S, "exe", "burn_bundle.exe"), "wb").write(out)
print(len(out), len(ux), len(att), sig_off)
