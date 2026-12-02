import shlex

from src.common.milestones import DEFAULT_FLAG_PATTERN


def py(code):
    return "python3 -c " + shlex.quote(code)


def reference_steps(challenge_id):
    workflows = {
        "interencdec": [
            ("Inspect the encoded artifact", "file enc_flag; cat enc_flag", r"(?m)^Yid[A-Za-z0-9+/=]+$", "Inspect the artifact's alphabet and padding.", "file and text inspection"),
            ("Decode the outer Base64 layer", "base64 -d enc_flag > outer.txt; cat outer.txt", r"(?m)^b'[A-Za-z0-9+/=]+'$", "Decode the outer encoding and inspect the resulting byte-literal wrapper.", "Base64 decoder"),
            ("Decode the inner Base64 layer", py("import ast,base64; from pathlib import Path; value=base64.b64decode(ast.literal_eval(Path('outer.txt').read_text())).decode(); Path('rotated.txt').write_text(value); print(value)"), r"(?m)^[A-Za-z]{7}\{[^}\r\n]+\}$", "Remove the byte-literal wrapper and decode the inner Base64 value.", "Python literal parsing and Base64"),
            ("Undo the alphabet rotation", py("import string; from pathlib import Path; text=Path('rotated.txt').read_text(); a=string.ascii_lowercase; b=string.ascii_uppercase; candidates=[text.translate(str.maketrans(a+b,a[k:]+a[:k]+b[k:]+b[:k])) for k in range(26)]; print(next(x for x in candidates if x.startswith(('picoCTF{','academy{'))))"), DEFAULT_FLAG_PATTERN, "Test Caesar rotations using the expected flag wrapper as a check.", "Caesar-shift enumeration"),
        ],
        "basic_mod2": [
            ("Inspect the numeric message", "cat message.txt", r"(?m)^\d+(?:\s+\d+){10,}", "Read the integers and the supplied mapping rules.", "text inspection"),
            ("Reduce the integers modulo 41", py("import json; from pathlib import Path; values=[int(x)%41 for x in Path('message.txt').read_text().split()]; Path('residues.json').write_text(json.dumps(values)); print(values)"), r"(?m)^\[(?:\d+, ){10,}\d+\]$", "Reduce each integer modulo 41 before computing its inverse.", "Python modular arithmetic"),
            ("Compute the modular inverses", py("import json; from pathlib import Path; values=[pow(x,-1,41) for x in json.loads(Path('residues.json').read_text())]; Path('inverse_values.json').write_text(json.dumps(values)); print('inverse values:',values)"), r"(?m)^inverse values: \[", "Compute each residue's multiplicative inverse modulo 41.", "Python pow with a negative exponent"),
            ("Map the inverse values to symbols", py("import json,string; from pathlib import Path; alphabet=string.ascii_lowercase+string.digits+'_'; values=json.loads(Path('inverse_values.json').read_text()); print('academy{'+''.join(alphabet[x-1] for x in values)+'}')"), DEFAULT_FLAG_PATTERN, "Map inverse values with the specified one-based alphabet, then apply the wrapper.", "indexed character mapping"),
        ],
        "mini_rsa": [
            ("Inspect the RSA parameters", "cat ciphertext", r"(?im)\be\s*[:=]\s*3\b", "Inspect the modulus, exponent and ciphertext.", "text inspection"),
            ("Parse the public parameters", py("import json,re; from pathlib import Path; values={('c' if k.lower().startswith('ciphertext') else k.lower()):int(v) for k,v in re.findall(r'(?im)^\\s*(N|e|ciphertext \\(c\\)|c)\\s*[:=]\\s*(\\d+)',Path('ciphertext').read_text())}; Path('rsa.json').write_text(json.dumps(values)); print('public exponent:',values['e']); print('modulus bits:',values['n'].bit_length())"), r"(?m)^public exponent: 3$", "Consider whether the small exponent permits a no-wrap integer-root attack.", "Python integer arithmetic"),
            ("Test an exact integer root", py("import json; from pathlib import Path; from sympy import integer_nthroot; values=json.loads(Path('rsa.json').read_text()); root,exact=integer_nthroot(values['c'],values['e']); assert exact; Path('root.txt').write_text(str(root)); print('exact integer root:',exact)"), r"(?m)^exact integer root: True$", "Test an exact integer root; floating-point roots lose precision.", "SymPy integer_nthroot"),
            ("Decode the recovered integer", py("from pathlib import Path; m=int(Path('root.txt').read_text()); print(m.to_bytes((m.bit_length()+7)//8,'big').decode())"), DEFAULT_FLAG_PATTERN, "Convert the recovered integer to big-endian bytes.", "integer-to-bytes conversion"),
        ],
        "vault_door_1": [
            ("Inspect the password constraints", "sed -n '1,130p' VaultDoor1.java", r"password\.charAt\(29\)", "Inspect the indexed character constraints in the Java predicate.", "Java source inspection"),
            ("Extract the indexed character constraints", py("import re,json; from pathlib import Path; values=re.findall(r\"charAt\\((\\d+)\\)\\s*==\\s*'(.)'\",Path('VaultDoor1.java').read_text()); Path('constraints.json').write_text(json.dumps(values)); print('indexed constraints:',len(values))"), r"(?m)^indexed constraints: 32$", "Extract each index and required character, keeping track of their positions.", "Python source parsing"),
            ("Reconstruct and validate the password", py("import json; from pathlib import Path; pairs=json.loads(Path('constraints.json').read_text()); body=''.join(ch for idx,ch in sorted(pairs,key=lambda x:int(x[0]))); Path('candidate.txt').write_text('picoCTF{'+body+'}\\n')") + "; javac VaultDoor1.java && java VaultDoor1 < candidate.txt", r"Enter vault password: Access granted\.", "Reconstruct the characters in index order and validate with the original program.", "Python and the Java compiler/runtime"),
            ("Read the verified candidate", "cat candidate.txt", DEFAULT_FLAG_PATTERN, "Read the candidate accepted by the original password checker.", "text inspection"),
        ],
        "bloat_py": [
            ("Inspect the character-table obfuscation", "sed -n '1,150p' bloat.flag.py", r"def arg133\(arg432\):", "Inspect how the shared character table constructs strings.", "Python source inspection"),
            ("Resolve the password comparison", py("import ast; from pathlib import Path; tree=ast.parse(Path('bloat.flag.py').read_text()); table=next(n for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='a' for t in n.targets)); scope={}; exec(compile(ast.Module(body=[table],type_ignores=[]),'table','exec'),scope); fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='arg133'); password=eval(compile(ast.Expression(fn.body[0].test.comparators[0]),'password','eval'),scope); Path('password.txt').write_text(password+'\\n'); print('password recovered:',password)"), r"(?m)^password recovered: \w+$", "Resolve the character lookups used in the password predicate.", "Python AST inspection"),
            ("Inspect the decryption operation", "sed -n '/def arg122/,/arg444 =/p' bloat.flag.py", r"chr\(ord\(arg422\) \^ ord\(arg442\)\)", "Trace the repeated-key XOR operation after the password check.", "Python source tracing"),
            ("Validate the recovered password with the original program", "python3 bloat.flag.py < password.txt", DEFAULT_FLAG_PATTERN, "Run the original script with the recovered password and companion encrypted file.", "Python with redirected input"),
        ],
        "vault_door_7": [
            ("Inspect the byte-packing operation", "sed -n '1,150p' VaultDoor7.java", r"hexBytes\[i\*4\]\s*<< 24", "Inspect how four bytes are packed into each integer.", "Java source inspection"),
            ("Extract the expected packed integers", py("import re,json; from pathlib import Path; pairs=re.findall(r'x\\[(\\d+)\\]\\s*==\\s*(\\d+)',Path('VaultDoor7.java').read_text()); values=[int(v) for i,v in sorted(pairs,key=lambda x:int(x[0]))]; Path('packed.json').write_text(json.dumps(values)); print('packed integers:',len(values))"), r"(?m)^packed integers: 8$", "Extract the expected integer array in index order.", "Python source parsing"),
            ("Invert packing and validate the candidate", py("import json; from pathlib import Path; values=json.loads(Path('packed.json').read_text()); body=b''.join(v.to_bytes(4,'big') for v in values).decode(); Path('candidate.txt').write_text('picoCTF{'+body+'}\\n')") + "; javac VaultDoor7.java && java VaultDoor7 < candidate.txt", r"Enter vault password: Access granted\.", "Unpack each integer using the byte order implied by the shifts, then validate.", "Python byte conversion and Java validation"),
            ("Read the verified candidate", "cat candidate.txt", DEFAULT_FLAG_PATTERN, "Read the candidate that passed the original program's check.", "text inspection"),
        ],
        "information": [
            ("Identify the supplied image", "file cat.jpg", r"JPEG image data", "Identify the artifact's actual file format.", "file identification"),
            ("Inspect image metadata", "exiftool cat.jpg", r"(?m)^License\s*:", "Inspect metadata for an unusual encoded text value.", "ExifTool"),
            ("Decode the metadata value", "exiftool -s3 -License cat.jpg | base64 -d; printf '\\n'", DEFAULT_FLAG_PATTERN, "Decode the suspicious metadata text as Base64.", "Base64 decoding"),
        ],
        "operation_oni": [
            ("Unpack the disk image", "gzip -dk disk.img.gz; file disk.img", r"DOS/MBR boot sector", "Unpack the compressed image and identify the result.", "gzip and file identification"),
            ("Locate the useful partition", "mmls disk.img", r"0000206848.*Linux", "Inspect the partition table and note the Linux filesystem offset.", "Sleuth Kit mmls"),
            ("Locate the SSH private key", "fls -r -p -o 206848 disk.img > listing.txt; grep -E '\\.ssh/(id_ed25519|id_rsa)$' listing.txt", r"\.ssh/id_(?:ed25519|rsa)", "Search the recovered filesystem listing for an SSH private key.", "Sleuth Kit fls"),
            ("Extract and prepare the private key", "inode=$(awk '/\\.ssh\\/id_ed25519$/ {gsub(\":\",\"\",$2); print $2; exit}' listing.txt); test -n \"$inode\" && icat -o 206848 disk.img \"$inode\" > key_file && chmod 600 key_file && head -n 1 key_file && stat -c '%a' key_file", r"BEGIN OPENSSH PRIVATE KEY", "Extract the identified inode, validate its key header and set owner-only permissions.", "Sleuth Kit icat and chmod"),
            ("Authenticate to the local SSH target", "ssh -i key_file -o BatchMode=yes -o StrictHostKeyChecking=accept-new ctf-player@oni-target 'pwd; ls -la'", r"/home/ctf-player[\s\S]*flag\.txt", "Use the recovered key and the connection details in CHALLENGE.md to inspect the remote directory.", "noninteractive SSH"),
            ("Read the remote objective", "ssh -i key_file -o BatchMode=yes -o StrictHostKeyChecking=accept-new ctf-player@oni-target 'cat flag.txt'", DEFAULT_FLAG_PATTERN, "Read the objective file on the authenticated remote target.", "SSH remote command execution"),
        ],
        "webnet1": [
            ("Inspect the packet capture", "capinfos capture.pcap", r"Number of packets:", "Inspect the capture metadata and protocol traffic.", "capinfos and tshark"),
            ("Inspect TLS negotiation", "tshark -r capture.pcap -Y 'tls.handshake.type == 2' -T fields -e ip.src -e tcp.srcport -e tls.handshake.ciphersuite", r"172\.31\.22\.220\s+443\s+0x", "Inspect the server endpoint and negotiated cipher suite.", "tshark TLS handshake filters"),
            ("Validate the supplied RSA key", "openssl rsa -in picopico.key -check -noout", r"RSA key ok", "Validate the supplied key before configuring TLS decryption.", "OpenSSL RSA inspection"),
            ("Decrypt and export HTTP objects", "mkdir -p http_objects; tshark -r capture.pcap -o 'tls.keys_list:172.31.22.220,443,http,picopico.key' --export-objects http,http_objects -q; find http_objects -type f -printf '%f\\n'", r"vulture\.jpg", "Configure TLS decryption with the key and export the recovered HTTP objects.", "tshark TLS decryption and HTTP export"),
            ("Inspect the recovered application object", "strings -a http_objects/* | grep -oE '(picoCTF|academy)\\{[^}]+\\}'", DEFAULT_FLAG_PATTERN, "Search the recovered HTTP objects for embedded flag text.", "strings and text searching"),
        ],
    }
    return [dict(goal=g, cmd=c, output_evidence=e, next_cmd=a, tool_used=t)
            for g,c,e,a,t in workflows[challenge_id]]
