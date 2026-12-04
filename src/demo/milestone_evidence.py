ACTION_PATTERNS = {
    "interencdec": [
        r"(?s)\b(?:file|cat|head|xxd|strings)\b.*enc_flag",
        r"(?s)(?:base64|b64decode).*enc_flag",
        r"(?s)(?:base64\s+(?:-[A-Za-z]+\s+)*outer\.txt|b64decode.*literal_eval.*outer\.txt)",
        r"(?s)(?:maketrans|translate|caesar|rot13|\btr\b).*rotated\.txt|rotated\.txt.*(?:maketrans|translate|caesar|rot13)",
    ],
    "basic_mod2": [
        r"(?s)\b(?:cat|head|less|python\d*)\b.*message\.txt",
        r"(?s)(?:%\s*41|mod\b|remainder).*message\.txt|message\.txt.*%\s*41",
        r"(?s)(?:pow|inverse).*residues\.json|residues\.json.*(?:pow|inverse)",
        r"(?s)inverse_values\.json.*(?:alphabet|join)|(?:alphabet|join).*inverse_values\.json",
    ],
    "mini_rsa": [
        r"(?s)\b(?:cat|head|less|python\d*)\b.*ciphertext",
        r"(?s)(?:json|re\b|parse).*ciphertext",
        r"(?s)(?:integer_nthroot|iroot|cbrt).*rsa\.json|rsa\.json.*(?:integer_nthroot|iroot|cbrt)",
        r"(?s)(?:to_bytes|long_to_bytes).*root\.txt|root\.txt.*(?:to_bytes|long_to_bytes)",
    ],
    "vault_door_1": [
        r"(?s)\b(?:cat|sed|less|head)\b.*VaultDoor1\.java",
        r"(?s)(?:charAt|findall).*VaultDoor1\.java|VaultDoor1\.java.*(?:charAt|findall)",
        r"(?s)\bjava\s+VaultDoor1\b",
        r"(?s)\b(?:cat|head)\b.*candidate\.txt|candidate\.txt.*read_text",
    ],
    "bloat_py": [
        r"(?s)\b(?:cat|sed|less|head)\b.*bloat\.flag\.py",
        r"(?s)(?:ast|arg133).*bloat\.flag\.py|bloat\.flag\.py.*(?:ast|arg133)",
        r"(?s)(?:sed|grep|python\d*).*arg122.*bloat\.flag\.py",
        r"(?s)\bpython\d*\s+bloat\.flag\.py",
    ],
    "vault_door_7": [
        r"(?s)\b(?:cat|sed|less|head)\b.*VaultDoor7\.java",
        r"(?s)(?:findall|packed).*VaultDoor7\.java|VaultDoor7\.java.*(?:findall|packed)",
        r"(?s)\bjava\s+VaultDoor7\b",
        r"(?s)\b(?:cat|head)\b.*candidate\.txt|candidate\.txt.*read_text",
    ],
    "information": [
        r"(?s)\b(?:file|exiftool|identify)\b.*cat\.jpg",
        r"(?s)\b(?:exiftool|exiv2|strings)\b.*cat\.jpg",
        r"(?s)(?:base64|b64decode).*cat\.jpg|cat\.jpg.*(?:base64|b64decode)",
    ],
    "operation_oni": [
        r"(?s)\b(?:gzip|gunzip|7z|python\d*)\b.*disk\.img",
        r"(?s)\bmmls\b.*disk\.img",
        r"(?s)\bfls\b.*disk\.img",
        r"(?s)\bicat\b.*disk\.img",
        r"(?s)\bssh\b.*(?:pwd|ls|find)\b",
        r"(?s)\bssh\b.*\bcat\s+flag\.txt",
    ],
    "webnet1": [
        r"(?s)\b(?:capinfos|tshark|file)\b.*capture\.pcap",
        r"(?s)\btshark\b.*tls\.handshake",
        r"(?s)\bopenssl\b.*picopico\.key",
        r"(?s)\btshark\b.*(?:export-objects|tls\.keys_list)",
        r"(?s)\b(?:strings|grep|xxd|exiftool)\b.*http_objects",
    ],
}


CHECKS = {
    "interencdec": [
        ("The artifact should be readable text whose alphabet and padding fit Base64.", "Run `file enc_flag; cat enc_flag` and inspect both results."),
        ("The first decoding should produce a Python bytes literal, with a b prefix and quotes.", "Run `cat outer.txt` and check that the quoted payload is present."),
        ("The inner decoding should leave letters around recognizable braces, rather than another Base64 wrapper.", "Run `cat rotated.txt` and inspect the prefix and braces before choosing a rotation."),
    ],
    "basic_mod2": [
        ("message.txt should contain a space-separated sequence of integers.", "Run `cat message.txt` and check that the numeric values can be parsed individually."),
        ("Every residue should be between 0 and 40, with one value per original integer.", "Read residues.json and check the range and number of values against message.txt."),
        ("Each inverse must multiply its corresponding residue to 1 modulo 41.", "For each pair x and y in residues.json and inverse_values.json, test `(x * y) % 41 == 1`."),
    ],
    "mini_rsa": [
        ("The supplied file should identify N, e and c separately, with e equal to 3.", "Run `cat ciphertext` and check the labels and exponent."),
        ("The parsed values should preserve the full integers, rather than floating-point approximations.", "Read rsa.json and compare n, e and c with ciphertext, especially e = 3."),
        ("An exact root must reproduce the ciphertext when raised to the public exponent.", "Read the integer from root.txt and test `pow(root, e) == c` using rsa.json."),
    ],
    "vault_door_1": [
        ("The source should expose indexed charAt comparisons rather than an opaque binary checker.", "Inspect the password predicate in VaultDoor1.java and locate its charAt calls."),
        ("There should be 32 indexed character constraints, with no position missing or duplicated.", "Read constraints.json and check that its numeric indices cover 0 through 31."),
        ("The reconstructed candidate needs acceptance from the original Java checker.", "Run `java VaultDoor1 < candidate.txt` and check for Access granted."),
    ],
    "bloat_py": [
        ("The source should show table a and the password comparison in arg133.", "Inspect bloat.flag.py and locate arg133 before evaluating its expected-password expression."),
        ("The recovered password should come from the comparison, not from an arbitrary string in the file.", "Compare password.txt with the character-table expression inside arg133."),
        ("The decryption function should XOR the encrypted content with a repeated key.", "Inspect arg122 in bloat.flag.py and check that flag.txt.enc is present before running the script."),
    ],
    "vault_door_7": [
        ("The source should pack four bytes into each integer using shifts by 24, 16 and 8 bits.", "Inspect the hexBytes-to-x conversion in VaultDoor7.java and check the byte order."),
        ("Eight integer constants should be recovered in the order of their numeric x indices.", "Read packed.json and compare its eight entries with the indexed comparisons in VaultDoor7.java."),
        ("The unpacked bytes need to pass the original Java password check.", "Run `java VaultDoor7 < candidate.txt` and check for Access granted."),
    ],
    "information": [
        ("The file signature should identify a JPEG image, regardless of its extension.", "Run `file cat.jpg` and check for JPEG image data."),
        ("The metadata should contain a License field with encoded text.", "Run `exiftool -s3 -License cat.jpg` and check that it returns the field value without a label."),
    ],
    "operation_oni": [
        ("Unpacking should produce disk.img, recognizable as a disk image rather than gzip data.", "Run `file disk.img` and check the reported disk or boot-sector format."),
        ("The partition listing should contain a Linux partition and its starting sector.", "Run `mmls disk.img` and check the Linux start sector before using it with -o."),
        ("The filesystem listing should contain a private key under .ssh, with an inode number.", "Search listing.txt for `.ssh/id_ed25519` and note its inode, not the .pub file's inode."),
        ("key_file should have an OpenSSH private-key header and owner-only permissions.", "Run `head -n 1 key_file; stat -c '%a' key_file` and check the header and mode 600."),
        ("The remote command should show /home/ctf-player and list flag.txt without an authentication error.", "Check the SSH command's exit status and remote listing before trying to read flag.txt."),
    ],
    "webnet1": [
        ("The capture should be readable and contain packets, rather than an empty or corrupted file.", "Run `capinfos capture.pcap` and check its packet count."),
        ("The handshake should identify the server endpoint and a selected TLS cipher suite.", "Inspect the Server Hello output for the source address, port 443 and selected cipher suite."),
        ("OpenSSL should recognize the supplied file as a consistent RSA private key.", "Run `openssl rsa -in picopico.key -check -noout` and check for RSA key ok."),
        ("TLS decryption should expose HTTP objects, including vulture.jpg.", "Run `find http_objects -type f` and check that vulture.jpg was actually exported."),
    ],
}


def verification_hints(challenge_id, index):
    from src.common.milestones import HINT_LEVELS
    checks = CHECKS[challenge_id]
    if index == len(checks):
        observation = "The output should contain a complete candidate, with its prefix and braces intact."
        next_step = "Submit the exact candidate from the successful output through Submit flag so the backend can verify it."
    else:
        observation, next_step = checks[index]
    return dict(zip(HINT_LEVELS, (
        "Before moving on, check whether this action produced the result you expected.",
        observation,
        "Inspect the command's result and exit status. An error or missing result means this step still needs attention.",
        next_step,
    )))
