HINTS = {
    "interencdec": [
        (
            "An encoded file can still be ordinary text. Start by looking at what is actually in this one.",
            "Look at the characters and any padding at the end of enc_flag. Do they resemble a familiar text encoding?",
            "Use file to identify the artifact, then cat to inspect its contents before choosing a decoder.",
            "Run `file enc_flag; cat enc_flag` and check whether the text fits the Base64 alphabet.",
        ),
        (
            "Decoding one layer may reveal another representation rather than readable words.",
            "The text in enc_flag uses the letters, digits and padding associated with Base64.",
            "Try a Base64 decoder and inspect the result carefully, including any quotes around it.",
            "Run `base64 -d enc_flag > outer.txt; cat outer.txt`. Keep the result for the next step.",
        ),
        (
            "The surrounding notation describes bytes; it is not part of the encoded message inside them.",
            "A result beginning with b followed by a quote is a Python byte literal. Its contents can have another encoding layer.",
            "Use ast.literal_eval to read the byte literal safely, then Base64-decode those bytes.",
            "In Python, apply `base64.b64decode(ast.literal_eval(Path('outer.txt').read_text()))` and save the decoded text as rotated.txt.",
        ),
        (
            "If punctuation looks right but the letters do not, a letter substitution may be the remaining step.",
            "The braces survived the decoding. Compare the letters before them with the expected flag prefix.",
            "Try all 26 Caesar shifts, preserving case and leaving digits and punctuation unchanged.",
            "Read rotated.txt in Python and print each alphabet rotation. Look for a readable candidate with the expected flag prefix, then submit it for verification.",
        ),
    ],
    "basic_mod2": [
        (
            "Treat this as a sequence of numbers before trying to read it as text.",
            "The spaces separate individual values in message.txt. The description tells you how each value becomes a character.",
            "Read the file and write down the transformation order: remainder, modular inverse, then character mapping.",
            "Run `cat message.txt` and compare the numeric sequence with the mapping rules in the challenge description.",
        ),
        (
            "Modular arithmetic lets you replace a large number with a smaller equivalent representative.",
            "The modulus here is 41. Each remainder should therefore be between 0 and 40.",
            "Parse the space-separated numbers in Python and apply `% 41` to each one, keeping their order.",
            "Use `[int(x) % 41 for x in Path('message.txt').read_text().split()]` and save the resulting list as residues.json.",
        ),
        (
            "A modular inverse is different from an ordinary reciprocal or a negative number.",
            "For each residue x, you need a value y such that `(x * y) % 41 == 1`.",
            "Python's three-argument pow can compute modular inverses directly. Apply it to every residue.",
            "Read residues.json, compute `pow(x, -1, 41)` for each value, and save the list as inverse_values.json. Check a few products modulo 41.",
        ),
        (
            "The inverse values are character positions, so the indexing convention matters.",
            "The mapping starts at 1, while a Python string starts at index 0. Remember to adjust by one.",
            "Build the specified alphabet from lowercase letters, digits and underscore, then look up each inverse in order.",
            "Use `alphabet = string.ascii_lowercase + string.digits + '_'` and join `alphabet[x - 1]` for the inverse values. Apply the wrapper specified by this local challenge.",
        ),
    ],
    "mini_rsa": [
        (
            "Before trying to break RSA, check which public values the challenge has given you.",
            "The file ciphertext contains the modulus, exponent and encrypted integer. The exponent is unusually small.",
            "Read the parameters as integers and distinguish the ciphertext from the modulus.",
            "Run `cat ciphertext` and identify N, e and c. Note the value of e before choosing an attack.",
        ),
        (
            "RSA reduces an exponentiated message modulo N. Sometimes a short message never reaches that modulus.",
            "With e equal to 3, consider what c would be if the modular reduction did not change the result.",
            "Parse N, e and c into Python integers. Test the small-message possibility before attempting to factor N.",
            "Store the parsed values under n, e and c in rsa.json, then print e and `n.bit_length()` to confirm they were read correctly.",
        ),
        (
            "If there was no modular wraparound, recovering the message is an integer-root problem.",
            "You need an exact cube root of c. A close floating-point answer is not enough for a large integer.",
            "Use SymPy's integer_nthroot, which returns both a root and an exactness check.",
            "Evaluate `root, exact = integer_nthroot(c, e)` using rsa.json. Require exact to be True and save root as text in root.txt.",
        ),
        (
            "The recovered integer represents the message bytes, rather than the message's printed decimal digits.",
            "Convert it using big-endian order. Its bit length tells you how many bytes are needed.",
            "Use int.to_bytes, then decode the resulting byte string as text.",
            "Read m from root.txt and print `m.to_bytes((m.bit_length() + 7) // 8, 'big').decode()`. Submit the resulting candidate for verification.",
        ),
    ],
    "vault_door_1": [
        (
            "The checker tells you what it accepts. Read its conditions before guessing a password.",
            "Each charAt call constrains one position, and the checks are not written in password order.",
            "Inspect VaultDoor1.java and separate the wrapper handling from the character comparisons.",
            "Run `sed -n '1,130p' VaultDoor1.java` and locate the indexed character checks.",
        ),
        (
            "Think of each comparison as an index-and-character pair to put back in order.",
            "Keep the numeric index with its required character. Reading the characters in source order will scramble them.",
            "Extract the charAt comparisons with a small Python script or make an indexed table by hand.",
            r"Match `charAt\((\d+)\)\s*==\s*'(.)'` in VaultDoor1.java and save the index/character pairs as constraints.json. There should be 32 pairs.",
        ),
        (
            "Once the characters are ordered, use the original program to check your reconstruction.",
            "Sort the indices as numbers, so position 10 does not accidentally come before position 2.",
            "Join the sorted characters, add the wrapper expected by the Java program, and pass the candidate to that program.",
            "Save the wrapped candidate in candidate.txt, then run `javac VaultDoor1.java && java VaultDoor1 < candidate.txt`. Look for Access granted.",
        ),
        (
            "An accepted password is useful evidence. Make sure you submit the same candidate that was checked.",
            "The candidate is already in candidate.txt, including the wrapper required by the checker.",
            "Read the saved file rather than reconstructing or retyping its contents.",
            "Run `cat candidate.txt` and submit the exact candidate shown.",
        ),
    ],
    "bloat_py": [
        (
            "Obfuscated names make the program harder to read, but its data flow still gives you a way through.",
            "Many expressions index the same character table. Find where input is compared before following every function.",
            "Inspect bloat.flag.py for the shared table, password predicate and function calls that follow acceptance.",
            "Run `sed -n '1,150p' bloat.flag.py` and locate the character table a and the comparison inside arg133.",
        ),
        (
            "The password comparison is assembled from character lookups, so it can be evaluated without guessing.",
            "Follow the table indices on the expected side of the comparison in arg133.",
            "Resolve that one expression using the table. Python's AST can isolate it without executing the whole script.",
            "Parse bloat.flag.py with ast, resolve the comparison in arg133 against table a, and write the recovered password plus a newline to password.txt.",
        ),
        (
            "Passing the password check is only part of the program. Trace how it turns the encrypted file into output.",
            "In arg122, look for XOR between characters and notice how the key is repeated.",
            "Follow the arguments into arg122 and identify the companion file it reads before changing any code.",
            "Run `sed -n '/def arg122/,/arg444 =/p' bloat.flag.py`. Check that flag.txt.enc is present beside the script.",
        ),
        (
            "You can let the original program do the decryption once you have the input it expects.",
            "The script needs both the recovered password and its encrypted companion file in the current directory.",
            "Feed password.txt to the script through standard input and inspect the output.",
            "Run `python3 bloat.flag.py < password.txt` from /challenge, then submit the candidate it prints.",
        ),
    ],
    "vault_door_7": [
        (
            "The checker groups password bytes into numbers. Understanding that grouping lets you reverse it.",
            "Look at the shifts by 24, 16 and 8 bits. They tell you where each byte sits in an integer.",
            "Inspect VaultDoor7.java and follow one group of four bytes through the packing expression.",
            "Run `sed -n '1,150p' VaultDoor7.java` and locate the construction of x from hexBytes.",
        ),
        (
            "The expected integers are packed pieces of the password, rather than independent checks to brute-force.",
            "There are eight expected x values. Preserve their numeric index order when extracting them.",
            "Parse each `x[index] == value` comparison and collect the values into a list.",
            "Extract the eight indexed constants from VaultDoor7.java, sort by numeric index, and save their values as packed.json.",
        ),
        (
            "Reverse the packing one integer at a time, then validate the assembled password.",
            "The highest-shifted byte comes first, so each integer should become four bytes in big-endian order.",
            "Use to_bytes(4, 'big') for each value, join the bytes, and apply the wrapper required by the Java checker.",
            "Save the wrapped candidate in candidate.txt and run `javac VaultDoor7.java && java VaultDoor7 < candidate.txt`. Check that it grants access.",
        ),
        (
            "Use the successful local check to choose what you submit, rather than changing the candidate again.",
            "The accepted candidate is the one saved in candidate.txt, including its wrapper.",
            "Read the saved candidate and compare it with the input you just gave the Java program.",
            "Run `cat candidate.txt` and submit that exact candidate.",
        ),
    ],
    "information": [
        (
            "An image can carry useful information beyond the pixels you see.",
            "First confirm what kind of file cat.jpg actually is; an extension alone is not proof.",
            "Use file to inspect its signature before deciding which image-analysis tool to use.",
            "Run `file cat.jpg` and check the reported format.",
        ),
        (
            "Images often include descriptive metadata that does not appear when you open the picture.",
            "Look for a text field whose contents do not read like an ordinary description or credit.",
            "ExifTool can list the metadata fields. Pay attention to the License value and its character pattern.",
            "Run `exiftool cat.jpg` and inspect the License field for encoded text.",
        ),
        (
            "A suspicious metadata value may be an encoding rather than encrypted data.",
            "The License text has the alphabet and padding associated with Base64. Decode the value without its field label.",
            "Use ExifTool's raw-value output and pipe it into a Base64 decoder.",
            "Run `exiftool -s3 -License cat.jpg | base64 -d`, then submit the decoded candidate for verification.",
        ),
    ],
    "operation_oni": [
        (
            "The download is compressed. You need the disk image inside it before inspecting its filesystem.",
            "The .gz suffix describes the outer compression, not the contents of the disk.",
            "Use gzip to unpack a copy while keeping the original download, then identify the result.",
            "Run `gzip -dk disk.img.gz; file disk.img`. If disk.img already exists, inspect that existing file.",
        ),
        (
            "A whole-disk image can contain several regions. Filesystem tools need to know where the useful partition begins.",
            "Find the Linux partition's Start value in the partition table. This is a sector offset.",
            "Use the Sleuth Kit tool mmls to read the partition layout before listing files.",
            "Run `mmls disk.img` and note the Linux partition start sector, 206848, for subsequent `-o` options.",
        ),
        (
            "SSH authentication material is usually stored in a user's .ssh directory.",
            "Look for private-key names such as id_ed25519 or id_rsa, rather than just their .pub companions.",
            "Use fls with recursive paths and the partition offset to search the image without mounting it.",
            "Run `fls -r -p -o 206848 disk.img > listing.txt`, then search listing.txt for `.ssh/id_ed25519`. Keep the inode number beside it.",
        ),
        (
            "A filesystem listing identifies a file, but you still need to recover its contents.",
            "The private key's inode lets icat extract it. SSH also expects private-key permissions to exclude other users.",
            "Extract the matching inode at the same partition offset, then check the key header and file permissions.",
            "Run `icat -o 206848 disk.img INODE > key_file` after replacing INODE with the number from listing.txt, then `chmod 600 key_file; head -n 1 key_file`.",
        ),
        (
            "Recovering the key and using it are separate steps. The next check is whether it authenticates to the challenge instance.",
            "Launch the instance with the interface button first. The local host is oni-target and the user is ctf-player.",
            "Pass the recovered key with ssh -i. This webshell needs a quoted remote command instead of an interactive SSH session.",
            "After launching the instance, run `ssh -i key_file -o BatchMode=yes -o StrictHostKeyChecking=accept-new ctf-player@oni-target 'pwd; ls -la'`.",
        ),
        (
            "You have authenticated successfully. Now inspect the objective file on the remote machine.",
            "The remote listing shows flag.txt. Reading a local file with that name would inspect a different filesystem.",
            "Use the same SSH connection, replacing the directory-listing command with a command that reads the remote file.",
            "Run `ssh -i key_file -o BatchMode=yes -o StrictHostKeyChecking=accept-new ctf-player@oni-target 'cat flag.txt'` and submit the returned candidate.",
        ),
    ],
    "webnet1": [
        (
            "Start by finding out what the capture contains before trying to extract individual files.",
            "The supplied capture.pcap records network traffic; the companion key may help explain encrypted connections.",
            "Use capinfos for capture metadata, then inspect the protocols with tshark.",
            "Run `capinfos capture.pcap` to confirm the capture is readable and see its packet count.",
        ),
        (
            "A TLS handshake can reveal connection details even before the application data is decrypted.",
            "The server's address, port and selected cipher suite matter when configuring decryption.",
            "Filter for TLS Server Hello messages and print the server endpoint and cipher suite fields.",
            "Run `tshark -r capture.pcap -Y 'tls.handshake.type == 2' -T fields -e ip.src -e tcp.srcport -e tls.handshake.ciphersuite`.",
        ),
        (
            "Before blaming decryption settings, check that the supplied key can actually be read.",
            "picopico.key is the RSA key supplied with the capture. OpenSSL can check its consistency.",
            "Use OpenSSL's RSA check without printing the private key itself.",
            "Run `openssl rsa -in picopico.key -check -noout` and look for RSA key ok.",
        ),
        (
            "With a usable key and the correct endpoint, the encrypted traffic can expose recoverable application objects.",
            "Configure the server as 172.31.22.220 on port 443, with HTTP as the decrypted protocol.",
            "Give tshark the TLS key association and export the recovered HTTP objects into a directory.",
            "Run `mkdir -p http_objects; tshark -r capture.pcap -o 'tls.keys_list:172.31.22.220,443,http,picopico.key' --export-objects http,http_objects -q`, then list http_objects.",
        ),
        (
            "Recovered objects can contain readable text even when they are image files.",
            "Inspect the exported vulture.jpg and other HTTP objects rather than searching only the encrypted capture.",
            "Use strings on the recovered objects and look for text matching the expected flag format.",
            "Run `strings -a http_objects/*` and inspect the output for a complete candidate, then submit it for verification.",
        ),
    ],
}
