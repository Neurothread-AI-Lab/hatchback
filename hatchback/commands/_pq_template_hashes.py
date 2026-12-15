"""SHA-256 hashes of whitespace/EOL-normalized historical Hatchback template files.

Used by `hbk migrate-post-quantum` to distinguish unmodified template files from
user-customized files before replacing them automatically.

How to regenerate from git history:
    python3 -c '
    import hashlib, subprocess
    # Walk `git log --follow --name-only --format=COMMIT:%H -- <repo_path>`
    # Normalize CRLF/CR->LF, rstrip each line, strip trailing blank lines,
    # append single \n, and record hashlib.sha256(...).hexdigest().
    '
"""

from __future__ import annotations

import hashlib


def normalize_text_for_hash(content: str | bytes) -> bytes:
    """Normalize line endings and trailing whitespace for stable template comparison."""
    if isinstance(content, bytes):
        text = content.decode("utf-8", errors="replace")
    else:
        text = content
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def sha256_normalized(content: str | bytes) -> str:
    """Return the SHA-256 hex digest of normalized file content."""
    return hashlib.sha256(normalize_text_for_hash(content)).hexdigest()


KNOWN_HISTORICAL_TEMPLATE_HASHES: dict[str, frozenset[str]] = {
    "app/config/settings.py": frozenset(
        {
            "2e277a8d9397348942ef9e5eb99d1e79cbb5faaa9dadc0650d848fd7e7a1400a",  # 8e8deaa9 hatchback/template/app/config/settings.py
            "f3976f4bb7ec5975a672d599fb7ba7441fcc88a4fc5764cba5608a91684d4fed",  # 9793792f hatchback/template/app/config/settings.py
        }
    ),
    "app/config/database.py": frozenset(
        {
            "689642adcc9f9ddcf7e53bd8bb6ead824f1711914e500134be7b41b732014224",  # 9793792f hatchback/template/app/config/database.py
            "6b1fa53b789a4e45f3ecffada8b59db4b063f6f540aa9c1bb964092c47c86e0d",  # 618181ea hatchback/template/app/config/database.py
        }
    ),
    "app/services/auth.py": frozenset(
        {
            "8be72678ebb17a048fbb52b6734147c05556b208fb9dd9b0edc6815be819a8f7",  # 8e8deaa9 hatchback/template/app/services/auth.py
            "cc8d01c0b2ad18c8aaf29068ff783d7e6bf603724b84c9614987c0a5a0ae4474",  # 9793792f hatchback/template/app/services/auth.py
            "8254b85fb06f9124af08fd9658af69bba50a550cfc48468288be40403ff92298",  # 07e3d605 hatchback/template/app/services/auth.py
            "e561245870cbf191d43197e7210da6bd506de3ee11ae68bc3087099790c8e933",  # 618181ea hatchback/template/app/services/auth.py
            "15963841df5301e75ccf648554f21e572db4acbc630349f5291de3a3aae7d407",  # a85b7ee2 fast_fastapi/template/app/services/auth.py
        }
    ),
    "app/main.py": frozenset(
        {
            "a2dcb9288b5812dea59e697d30e4fb565adccbd094ab8c629ae53d6bbf385d9d",  # 8e8deaa9 hatchback/template/app/main.py
            "38e2f21c417589711ff3461226ac8e3cbd7ac2490e666883a60f3a14c96a78f5",  # 9793792f hatchback/template/app/main.py
            "9f3ba264f42c110f79c65e8b474deee289fcba935a33cb178c29b8da3e5247e3",  # 1f26478f hatchback/template/app/main.py
            "c5c9a575cb36604d69de35dbdf0e6155e4645cb31b1e36cd15a54084be7adeff",  # 618181ea hatchback/template/app/main.py
            "642564fbf930c96b3348323d07b5ebfbcdf1cfc649f03f770caa642c5e812ad1",  # a85b7ee2 fast_fastapi/template/app/main.py
        }
    ),
    "app/dependencies.py": frozenset(
        {
            "bff9e18f06d0b13e17aa541b7d98b0e2e595bf95b1e26e8997b982461bc444ee",  # 8e8deaa9 hatchback/template/app/dependencies.py
            "ad4a66d08ce2efa7e0da708d90207ddcbe1a22f7de34b075762ee097c2cdce77",  # 9793792f hatchback/template/app/dependencies.py
            "e25740734f38b5345c24d2d6b26167b3418c41b404a48eb806d13c5a568028c7",  # 618181ea hatchback/template/app/dependencies.py
            "2ce479b3f765620168bee32910194b6b3e48d48fac9d15784e60891f5e063e5a",  # a85b7ee2 fast_fastapi/template/app/dependencies.py
        }
    ),
    "app/schemas/user.py": frozenset(
        {
            "b3b252c06cac07b5096634a7a4ee70e8bd0b83a5ab1777b90a020ab683d10847",  # 9793792f hatchback/template/app/schemas/user.py
            "5c475b1dac3932962d63534e880f27c29249f2b885554cd36b46e686dd0c769d",  # 07e3d605 hatchback/template/app/schemas/user.py
            "7fc396f08733d449ac35d1a611124048cd6bf4cb5e4a0547183150e5f3d42426",  # 413bc096 hatchback/template/app/schemas/user.py
            "a91765981269275b5781fe69a5344c0980b755aea525307248f391166cc04a42",  # 618181ea hatchback/template/app/schemas/user.py
        }
    ),
    "app/routes/auth.py": frozenset(
        {
            "9ca93ec8b3a0e34d40bb978aaa5a7290d827bb96a3f381ac0f152bf1d9b1a420",  # 9793792f hatchback/template/app/routes/auth.py
            "fe366279b15b0a7a41e31c88741f2285331634c162426b42a30b9c959d1e5fa2",  # 07e3d605 hatchback/template/app/routes/auth.py
            "d80d7e5fea53b8dea343902581171b8d08d5c4e0623f36c59363b2e41fb53861",  # 20f2d810 hatchback/template/app/routes/auth.py
            "22f810c6d98568cab7e62152e57fc72aa08ab68d7e2baaf0a432ddfa65b25e5c",  # 413bc096 hatchback/template/app/routes/auth.py
            "d5eb2e812a36fd460db5deaddbed704ace7d280880be17d00b2f7b7a8b60e7b6",  # 618181ea hatchback/template/app/routes/auth.py
            "b9b5777d0f9a475f2a8b98f8bc7b353d4085df62ecbfeb88169791080fcf225e",  # a85b7ee2 fast_fastapi/template/app/routes/auth.py
        }
    ),
    "app/routes/tenant.py": frozenset(
        {
            "6ba6a98ef2cf77bebaed3f61e3fdb09613a56677a9494062a75318fc8511cbe8",  # 9793792f hatchback/template/app/routes/tenant.py
            "1db9465a1c0a4f570e1e725cdcaa2f17fa27e1ce1a64cece969f3ffeeeda1690",  # 20f2d810 hatchback/template/app/routes/tenant.py
            "de872ac0291549f47f45ca88ebdf16141ec6d663ab023e03e3e93bd83bfdaa5c",  # 618181ea hatchback/template/app/routes/tenant.py
            "2a1a7a4ce0e7fc3d6714e55815356570ec5957bad5f0f6286b3892a253599342",  # a85b7ee2 fast_fastapi/template/app/routes/tenant.py
        }
    ),
    "app/services/tenant.py": frozenset(
        {
            "d5ca7362774c02c4d3f6372f1a9302701a0e36b537f5a9770116facecaf1f37d",  # 9793792f hatchback/template/app/services/tenant.py
            "6319b2fb476f7c2308f5b2cd916855ef79eadac25f6c94eb9fcee9afe60ec5cb",  # 20f2d810 hatchback/template/app/services/tenant.py
            "5eeb578b345017f08d024064550dd45ac2934d0ff2fe0618993aee178d27ff08",  # 618181ea hatchback/template/app/services/tenant.py
        }
    ),
    "app/repositories/tenant.py": frozenset(
        {
            "a67dba20db6bb088a720821c051af6f6d9bab89337ea8da496987071d9d71835",  # 9793792f hatchback/template/app/repositories/tenant.py
            "6bf1757f15a104f469d75abdd56d71c7f7593c09a7dff2c7d957326a957d7c46",  # 618181ea hatchback/template/app/repositories/tenant.py
        }
    ),
    "app/repositories/base.py": frozenset(
        {
            "2ee7342abad17d0b8e36b16f84f155dd93bb0117f1e30a25a07e55b18b5f5d73",  # 9793792f hatchback/template/app/repositories/base.py
            "48048e398dd65b021b00650714bb4b1ef4865afe864731ecd46a793bc9b21384",  # 618181ea hatchback/template/app/repositories/base.py
        }
    ),
    "app/security/__init__.py": frozenset(
        {
            "ded9806fa344e06c9fa2fe5c53a96c2d04ceb584c5e9c45a4a080dbe88342779",  # 8e8deaa9 hatchback/template/app/security/__init__.py
        }
    ),
    "app/security/keys.py": frozenset(
        {
            "a2f11a31567f67b5668557b12264fddd0fabce260a1556915c86052ec721e6ca",  # 8e8deaa9 hatchback/template/app/security/keys.py
        }
    ),
    "app/security/tokens.py": frozenset(
        {
            "1e08a0a7c850f7661f91ca77f14a95942b4483f251bedf746249449e311d6355",  # 8e8deaa9 hatchback/template/app/security/tokens.py
        }
    ),
    "app/services/payment.py": frozenset(
        {
            "3dd2c52e6635a3b83be24d54f5c1c65a81ef11f36c68e751dfcdd89b0ab1c800",  # 9793792f hatchback/optional_templates/stripe/app/services/payment.py
            "6e76271a7bcf2ec7ebce755b82ff78df7482a0af748a2dba6d1c9fab9bbb24b5",  # 533ca721 hatchback/optional_templates/stripe/app/services/payment.py
        }
    ),
    "app/routes/payment.py": frozenset(
        {
            "7bd8a33bf0207e9c2b9544320176008255a0f41be6de57a35f768f46970108a4",  # 9793792f hatchback/optional_templates/stripe/app/routes/payment.py
            "eb888e88a9f5ac6379e5b33296f3f6f8bcc31dfd1097f16d9b312748a33f50da",  # 533ca721 hatchback/optional_templates/stripe/app/routes/payment.py
        }
    ),
    "app/repositories/payment.py": frozenset(
        {
            "2b2f5f322ac52d7d1c49178a58c79bd261cf4755b0a7a9c4c12b5aee8760be83",  # 9793792f hatchback/optional_templates/stripe/app/repositories/payment.py
            "6f7883083d549c401421d580a6ff883a876827ecc7affa7b46efc49e841d4124",  # 533ca721 hatchback/optional_templates/stripe/app/repositories/payment.py
        }
    ),
    "app/repositories/subscription.py": frozenset(
        {
            "4fac451919b628caf83df26fc1a686eb68b8b61c6fba1b05d1d5d978f060a01c",  # 9793792f hatchback/optional_templates/stripe/app/repositories/subscription.py
            "fcc1cd61241553b512d82355a02968bb80b02aa649e57558aa4deae416d8a393",  # 533ca721 hatchback/optional_templates/stripe/app/repositories/subscription.py
        }
    ),
    "Dockerfile": frozenset(
        {
            "aa9921106517defe9e0c11e6c9e2e62307ee982334351124ca78ec6388795aeb",  # 9793792f hatchback/optional_templates/docker/Dockerfile
            "05285cf421127eb007f63e4b834544df2c71bf106b8ea824a174b4932069b89e",  # 3eb4c6f0 hatchback/optional_templates/docker/Dockerfile
            "000be73347e18280a2359ae36db8c77b940cea3e9b437f12434c4336aa0dcfb5",  # 62136257 fast_fastapi/template/Dockerfile
            "6514bdf5174d521d5ebc63ef7d28254eb5f4b9d09ea3f1c00609dbfb7885fc61",  # a85b7ee2 fast_fastapi/template/Dockerfile
        }
    ),
    "pyproject.toml": frozenset(
        {
            "49472b98767a9ea8f4cc32e9708eb04f457f58750f57d800cb68d8abaae1ca16",  # 8e8deaa9 hatchback/template/pyproject.toml
            "c2dcf43ad8d57e3d5dacc5c0ae9771bcc506da170cd22a94004acc649f4b94a7",  # 34f7bc78 hatchback/template/pyproject.toml
        }
    ),
    "tests/conftest.py": frozenset(
        {
            "01dbb41ff5f1532912d7e5cb841e8fc0a252b955e75b59642ef0f1191922467e",  # 8e8deaa9 hatchback/template/tests/conftest.py
            "3823e293829ca47312035e79ec9635e82370f524ffced46343f6b2a7c6bd2830",  # 9793792f hatchback/template/tests/conftest.py
            "dbe25465d47c1d1151b7a13832820ffedd9dc76f78244feaf666e5acbcc7420e",  # 618181ea hatchback/template/tests/conftest.py
        }
    ),
    "tests/test_pq_auth.py": frozenset(
        {
            "27427be856f02eec35bfa3ee6265e3d9a2d28f068cd9e828a579048f247fd6cf",  # 8e8deaa9 hatchback/template/tests/test_pq_auth.py
            "5cce3a8d2aa37b7abb1c62a3864fbde78667df06f9b0d72e622a3e5bbb949bb0",  # 3e986a65 hatchback/template/tests/test_pq_auth.py
        }
    ),
    "tests/test_security.py": frozenset(
        {
            "efdca215ea52d80782434844e0d6735af6e6018cb3d0a159acca19f154860bd6",  # 8e8deaa9 hatchback/template/tests/test_security.py
            "ab4ca971afa4a4a477e39e4f8ba005dd4ecbf2f0814f3c961e84fd9dde6fcb5f",  # 9793792f hatchback/template/tests/test_security.py
        }
    ),
    "tests/test_tenants.py": frozenset(
        {
            "8677e27817be1a2522e202a3cc0b7ee5eaaea0d51393c00c404a77221229cceb",  # 8e8deaa9 hatchback/template/tests/test_tenants.py
            "139e5c075839fae882a3705cca6947fb1ca7f70d48d5bc148b4baf7a40bc0b70",  # 9793792f hatchback/template/tests/test_tenants.py
            "67eb49b30f474a191e73523d17902102412ef7b39b5453616aa9609db4084f34",  # 618181ea hatchback/template/tests/test_tenants.py
        }
    ),
    "tests/test_auth_recovery.py": frozenset(
        {
            "985787ae5713eb18b21533a6624229d7ee4fd58283e3771fe76068bcbd7b79e0",  # 8e8deaa9 hatchback/template/tests/test_auth_recovery.py
            "698d172c0f85c7d4472e96ae086460cbe68376752f492cb3ba93173efce51895",  # 07e3d605 hatchback/template/tests/test_auth_recovery.py
        }
    ),
    "tests/test_users.py": frozenset(
        {
            "1b15ecbd01fe803b949f6f99454ac8e7919d54efc8c19b3249b670f23caf9eca",  # 8e8deaa9 hatchback/template/tests/test_users.py
            "dbd815ec9c76666f5e7b4c13cbdc353c0c328ec872b08b8bdd9e5b2d989d2547",  # 9793792f hatchback/template/tests/test_users.py
            "aedb441e12f6536bd3a540e42a65ecc9b6a59b501b31e83352c6979c31b007a2",  # 618181ea hatchback/template/tests/test_users.py
        }
    ),
}
