import os
import sqlite3
import stat
import tempfile
import time
import unittest
from pathlib import Path

from wxv.adapter import WxCli
from wxv.cache import VaultStore, is_group_chat, is_openim, is_system_account, message_table_name
from wxv.cli import _parser, main as cli_main
from wxv.config import Settings
from wxv.followup import _select_balanced_leads, scan_followup
from wxv.images import scan_images
from wxv.messages import speaker_counts
from wxv.moments import query_moments
from wxv.pending import load_pending_state, save_pending_state, scan_pending
from wxv.redact import clean
from wxv.report import write_private_file
from wxv.rooms import members as read_room_members
from wxv.timeparse import format_ts
from wxv.transfers import scan_transfers
from wxv.xmlsafe import decode_blob, format_message, parse_xml_safe


def _build_synthetic_vault(root: Path, now: int) -> VaultStore:
    acct = root / "wxid_owner_0001"
    db_root = acct / "db_storage"
    for sub in ("contact", "session", "message", "sns", "favorite"):
        (db_root / sub).mkdir(parents=True, exist_ok=True)

    # 1. contact.db (100% synthetic fixture names & IDs)
    c_con = sqlite3.connect(db_root / "contact/contact.db")
    c_con.executescript(
        """
        CREATE TABLE contact (id INTEGER PRIMARY KEY, username TEXT, alias TEXT, remark TEXT, nick_name TEXT, chat_room_notify INTEGER);
        CREATE TABLE chat_room (id INTEGER PRIMARY KEY, username TEXT, owner TEXT, ext_buffer TEXT);
        CREATE TABLE chat_room_info_detail (username_ TEXT, announcement_ TEXT);
        CREATE TABLE chatroom_member (room_id INTEGER, member_id INTEGER);

        INSERT INTO contact VALUES (1, 'wxid_owner', 'owner_alias', '', 'OwnerDemo', 1);
        INSERT INTO contact VALUES (2, 'wxid_lead_silent', '', 'EnterpriseClientA', 'ClientA', 1);
        INSERT INTO contact VALUES (3, 'wxid_peer_risk', '', '', 'PeerDemo', 1);
        INSERT INTO contact VALUES (4, 'wxid_transfer_alarm', '', 'OrderUserB', 'AlarmUser', 1);
        INSERT INTO contact VALUES (5, 'bot_001@openim', '', 'AdBot', 'AdBot', 1);
        INSERT INTO contact VALUES (6, 'vip_002@openim', '', 'VipPartner', 'VipPartner', 1);
        INSERT INTO contact VALUES (7, 'biggroup@chatroom', '', 'LargeCommunity500', 'LargeCommunity500', 0);
        INSERT INTO contact VALUES (8, 'clientgroup@chatroom', '', 'ProjectGroup3', 'ProjectGroup3', 1);

        INSERT INTO chat_room VALUES (10, 'biggroup@chatroom', 'wxid_owner', '');
        INSERT INTO chat_room VALUES (11, 'clientgroup@chatroom', 'wxid_owner', '');
        """
    )
    for i in range(1, 26):
        c_con.execute("INSERT INTO chatroom_member VALUES (10, ?)", (i,))
    for i in (1, 2, 3):
        c_con.execute("INSERT INTO chatroom_member VALUES (11, ?)", (i,))
    c_con.commit()
    c_con.close()

    # 2. session.db
    s_con = sqlite3.connect(db_root / "session/session.db")
    s_con.executescript(
        """
        CREATE TABLE SessionTable (
            username TEXT, unread_count INTEGER, summary TEXT,
            last_timestamp INTEGER, sort_timestamp INTEGER,
            is_hidden INTEGER, last_msg_sender TEXT
        );
        """
    )
    sessions = [
        ("wxid_lead_silent", 0, "确认单发您了", now - 3 * 86400, now - 3 * 86400, 0, "wxid_owner"),
        ("wxid_peer_risk", 0, "嗯嗯", now - 2 * 86400, now - 2 * 86400, 0, "wxid_owner"),
        ("wxid_transfer_alarm", 0, "ok", now - 2 * 86400, now - 2 * 86400, 0, "wxid_transfer_alarm"),
        ("bot_001@openim", 3, "今晚直播报名截止！", now - 3600, now - 3600, 0, "bot_001@openim"),
        ("vip_002@openim", 1, "项目款已打请查收", now - 7200, now - 7200, 0, "vip_002@openim"),
        ("biggroup@chatroom", 20, "欢迎报名参加年会", now - 1800, now - 1800, 0, "wxid_peer_risk"),
        ("clientgroup@chatroom", 1, "@OwnerDemo 请发下验收单", now - 3600, now - 3600, 0, "wxid_lead_silent"),
    ]
    s_con.executemany("INSERT INTO SessionTable VALUES (?,?,?,?,?,?,?)", sessions)
    s_con.commit()
    s_con.close()

    # 3. message_0.db
    m_con = sqlite3.connect(db_root / "message/message_0.db")
    m_con.execute("CREATE TABLE Name2Id (user_name TEXT)")
    users = [
        "wxid_owner",
        "wxid_lead_silent",
        "wxid_peer_risk",
        "wxid_transfer_alarm",
        "bot_001@openim",
        "vip_002@openim",
        "biggroup@chatroom",
        "clientgroup@chatroom",
    ]
    uid_map = {}
    for idx, u in enumerate(users, 1):
        m_con.execute("INSERT INTO Name2Id(rowid, user_name) VALUES (?, ?)", (idx, u))
        uid_map[u] = idx

    def make_table(uname: str) -> str:
        t = message_table_name(uname)
        m_con.execute(
            f"""
            CREATE TABLE "{t}" (
                local_id INTEGER, server_id INTEGER, local_type INTEGER,
                create_time INTEGER, sort_seq INTEGER, real_sender_id INTEGER,
                message_content TEXT, packed_info_data BLOB
            )
            """
        )
        return t

    # Lead 1: Outgoing-last silent after quote & confirmation doc (3 days ago)
    t1 = make_table("wxid_lead_silent")
    m_con.executemany(
        f'INSERT INTO "{t1}" VALUES (?,?,?,?,?,?,?,NULL)',
        [
            (1, 101, 1, now - 3 * 86400 - 300, 1, uid_map["wxid_lead_silent"], "企业套餐多少钱，需要公司开票"),
            (2, 102, 1, now - 3 * 86400 - 120, 2, uid_map["wxid_owner"], "999元，我把确认单和报价单发您"),
            (3, 103, 1, now - 3 * 86400, 3, uid_map["wxid_owner"], "确认单发您了，签完就可以对公打款"),
        ],
    )

    # Lead 2: PeerDemo — fake invoice ask 14 messages earlier + benign tail (tests >=25-msg floor!)
    t2 = make_table("wxid_peer_risk")
    peer_rows = [
        (1, 201, 1, now - 2 * 86400 - 3000, 1, uid_map["wxid_peer_risk"], "我们不打款，帮我开10000的发票，手续费多少我转给你"),
        (2, 202, 1, now - 2 * 86400 - 2900, 2, uid_map["wxid_owner"], "这不是卖票吗，操作不了喔"),
    ]
    for i in range(3, 16):
        peer_rows.append(
            (i, 200 + i, 1, now - 2 * 86400 - (2000 - i * 60), i, uid_map["wxid_peer_risk"] if i % 2 else uid_map["wxid_owner"], f"闲聊消息 {i}")
        )
    peer_rows.append((16, 216, 1, now - 2 * 86400 - 60, 16, uid_map["wxid_peer_risk"], "您这边套餐是什么价？"))
    peer_rows.append((17, 217, 1, now - 2 * 86400, 17, uid_map["wxid_owner"], "999元"))
    m_con.executemany(f'INSERT INTO "{t2}" VALUES (?,?,?,?,?,?,?,NULL)', peer_rows)

    # Lead 3: Expired unreceived ¥500 transfer AFTER service delivery!
    t3 = make_table("wxid_transfer_alarm")
    tf_type = (2000 << 32) | 49
    tf_xml = (
        f"<msg><appmsg><wcpayinfo>"
        f"<paysubtype>1</paysubtype><feedesc>￥500.00</feedesc>"
        f"<transferid>TF5000001</transferid><invalidtime>{now - 86400}</invalidtime>"
        f"<pay_memo>DemoOrder</pay_memo><receiver_username>wxid_owner</receiver_username>"
        f"<payer_username>wxid_transfer_alarm</payer_username>"
        f"</wcpayinfo></appmsg></msg>"
    )
    m_con.executemany(
        f'INSERT INTO "{t3}" VALUES (?,?,?,?,?,?,?,NULL)',
        [
            (1, 301, tf_type, now - 2 * 86400, 1, uid_map["wxid_transfer_alarm"], tf_xml),
            (2, 302, 1, now - 2 * 86400 + 300, 2, uid_map["wxid_owner"], "可以了哈，您刷新看看"),
            (3, 303, 1, now - 2 * 86400 + 360, 3, uid_map["wxid_transfer_alarm"], "ok"),
        ],
    )

    # OpenIM bot (ME never replied) vs VIP OpenIM (ME replied before)
    t4 = make_table("bot_001@openim")
    m_con.execute(
        f'INSERT INTO "{t4}" VALUES (?,?,?,?,?,?,?,NULL)',
        (1, 401, 1, now - 3600, 1, uid_map["bot_001@openim"], "今晚直播报名截止，速领资料！"),
    )

    t5 = make_table("vip_002@openim")
    m_con.executemany(
        f'INSERT INTO "{t5}" VALUES (?,?,?,?,?,?,?,NULL)',
        [
            (1, 501, 1, now - 86400, 1, uid_map["wxid_owner"], "对公账号发您了"),
            (2, 502, 1, now - 7200, 2, uid_map["vip_002@openim"], "项目款已打请查收，发票下月开"),
        ],
    )

    # Big group (25 members, ad spam) vs small client group (3 members, @OwnerDemo)
    t6 = make_table("biggroup@chatroom")
    m_con.execute(
        f'INSERT INTO "{t6}" VALUES (?,?,?,?,?,?,?,NULL)',
        (1, 601, 1, now - 1800, 1, uid_map["wxid_peer_risk"], "wxid_peer_risk:\n欢迎报名参加年会，明天截止！"),
    )

    t7 = make_table("clientgroup@chatroom")
    m_con.executemany(
        f'INSERT INTO "{t7}" VALUES (?,?,?,?,?,?,?,NULL)',
        [
            (1, 701, 1, now - 86400, 1, uid_map["wxid_owner"], "wxid_owner:\n我们可以对公开普票"),
            (2, 702, 1, now - 3600, 2, uid_map["wxid_lead_silent"], "wxid_lead_silent:\n@OwnerDemo 请发下验收单"),
        ],
    )
    m_con.commit()
    m_con.close()

    # 4. sns.db (Moments — PeerDemo posts competitor ad!)
    sns_con = sqlite3.connect(db_root / "sns/sns.db")
    sns_con.execute("CREATE TABLE SnsTimeLine (tid TEXT, user_name TEXT, content TEXT)")
    sns_xml = (
        f"<SnsDataItem><TimelineObject><id>1001</id><username>wxid_peer_risk</username>"
        f"<createTime>{now - 3600}</createTime>"
        f"<contentDesc>代购。充自己的账号。质保30天，掉会员包补。可开发票，对公普票，可签合同。</contentDesc>"
        f"<ContentObject><type>1</type><mediaList></mediaList></ContentObject>"
        f"</TimelineObject></SnsDataItem>"
    )
    sns_con.execute("INSERT INTO SnsTimeLine VALUES ('1001', 'wxid_peer_risk', ?)", (sns_xml,))
    sns_con.commit()
    sns_con.close()

    return VaultStore(db_root, "wxid_owner")


class FusionTests(unittest.TestCase):
    def test_xmlsafe_rejects_xxe_doctype(self):
        malicious = '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><msg>&xxe;</msg>'
        self.assertIsNone(parse_xml_safe(malicious))

    def test_xmlsafe_quote_sanitizes_embedded_img_xml_and_aeskey(self):
        quote_type = (57 << 32) | 49
        raw_quote = (
            "<msg><appmsg><title>用这个</title><refermsg>"
            "<fromusr>wxid_owner</fromusr><displayname>OwnerDemo</displayname>"
            '<content>wxid_owner:\n&lt;?xml version="1.0"?&gt;&lt;msg&gt;&lt;img aeskey="secret1234567890" cdnurl="https://x.test"/&gt;&lt;/msg&gt;</content>'
            "</refermsg></appmsg></msg>"
        )
        rendered = format_message(quote_type, raw_quote)
        self.assertNotIn("aeskey", rendered)
        self.assertNotIn("secret1234567890", rendered)
        self.assertIn("[图片]", rendered)
        self.assertIn("用这个", rendered)

    def test_speaker_counts_ignores_raw_xml_and_system_msgs(self):
        counts = speaker_counts(
            [
                {"sender": "<msg><appmsg><title>hi</title></appmsg></msg>", "direction": "outgoing", "msg_type": 49},
                {"sender": "room@chatroom", "msg_type": 10000},
                {"sender_display_name": "Alice", "msg_type": 1},
            ]
        )
        speakers = {c["speaker"]: c["messages"] for c in counts}
        self.assertEqual(speakers, {"me": 1, "Alice": 1})

    def test_redact_masks_openim_gh_phone_custom_id_and_transfer_id(self):
        data = {
            "chat_id": "custom_legacy_wechat_id",
            "username": "legacy_user_99",
            "text": "contact 12345@openim gh_abc123 13812345678 aeskey=supersecret",
            "transfer_id": "1000050001202612249999",
            "raw": "should_be_dropped",
        }
        red = clean(data, identifiers=True)
        self.assertNotIn("raw", red)
        self.assertEqual(red["chat_id"], "[已脱敏]")
        self.assertEqual(red["username"], "[已脱敏]")
        self.assertNotIn("@openim", red["text"])
        self.assertNotIn("gh_abc123", red["text"])
        self.assertNotIn("13812345678", red["text"])
        self.assertIn("138****5678", red["text"])
        self.assertNotIn("supersecret", red["text"])
        self.assertEqual(red["transfer_id"], "***9999")

    def test_cli_accepts_global_flags_before_and_after_subcommand(self):
        p = _parser()
        a1 = p.parse_args(["--redact-identifiers", "--json", "followup", "--since", "7d"])
        a2 = p.parse_args(["followup", "--since", "7d", "--redact-identifiers", "--format", "json"])
        self.assertTrue(a1.redact_identifiers and a1.as_json)
        self.assertTrue(a2.redact_identifiers and a2.format == "json")

    def test_transfers_catches_expired_unreceived(self):
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            with _build_synthetic_vault(Path(tmp), now) as store:
                res = scan_transfers(store, since_ts=now - 7 * 86400, now=now)
                self.assertEqual(res["summary"]["alarm_count"], 1)
                self.assertEqual(res["summary"]["expired_unreceived_count"], 1)
                self.assertEqual(res["alarms"][0]["amount"], "500.00")
                self.assertEqual(res["totals"]["in"], {})

    def test_transfers_ignores_third_party_group_and_downgrades_superseded(self):
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            store = _build_synthetic_vault(Path(tmp), now)
            m_con = sqlite3.connect(store.db_storage / "message/message_0.db")
            tf_type = (2000 << 32) | 49
            t_big = message_table_name("biggroup@chatroom")
            third_party_xml = (
                f"wxid_peer_risk:\n<msg><appmsg><wcpayinfo><paysubtype>1</paysubtype>"
                f"<feedesc>￥199.00</feedesc><transferid>TF_GROUP_OTHER</transferid>"
                f"<invalidtime>{now - 3600}</invalidtime><receiver_username>wxid_lead_silent</receiver_username>"
                f"<payer_username>wxid_peer_risk</payer_username></wcpayinfo></appmsg></msg>"
            )
            m_con.execute(f'INSERT INTO "{t_big}" VALUES (99, 999, ?, ?, 99, 3, ?, NULL)', (tf_type, now - 7200, third_party_xml))
            t3 = message_table_name("wxid_transfer_alarm")
            re_send = (
                f"<msg><appmsg><wcpayinfo><paysubtype>1</paysubtype><feedesc>￥500.00</feedesc>"
                f"<transferid>TF500_RETRY</transferid><invalidtime>{now + 3600}</invalidtime>"
                f"<receiver_username>wxid_owner</receiver_username><payer_username>wxid_transfer_alarm</payer_username>"
                f"</wcpayinfo></appmsg></msg>"
            )
            re_recv = (
                f"<msg><appmsg><wcpayinfo><paysubtype>3</paysubtype><feedesc>￥500.00</feedesc>"
                f"<transferid>TF500_RETRY</transferid><receiver_username>wxid_owner</receiver_username>"
                f"<payer_username>wxid_transfer_alarm</payer_username></wcpayinfo></appmsg></msg>"
            )
            m_con.execute(f'INSERT INTO "{t3}" VALUES (10, 310, ?, ?, 10, 4, ?, NULL)', (tf_type, now - 3600, re_send))
            m_con.execute(f'INSERT INTO "{t3}" VALUES (11, 311, ?, ?, 11, 1, ?, NULL)', (tf_type, now - 3500, re_recv))
            m_con.commit()
            m_con.close()
            with store:
                res = scan_transfers(store, since_ts=now - 7 * 86400, now=now)
                self.assertEqual(res["summary"]["alarm_count"], 0)
                self.assertEqual(res["totals"]["in"].get("CNY"), "500.00")

    def test_moments_risk_scan_catches_competitor_peer(self):
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            with _build_synthetic_vault(Path(tmp), now) as store:
                res = query_moments(store, usernames=["wxid_peer_risk"], since_ts=now - 30 * 86400, risk_scan=True)
                self.assertEqual(res["summary"]["total"], 1)
                self.assertEqual(res["summary"]["suspicious_count"], 1)
                self.assertEqual(res["items"][0]["risk_flags"][0]["code"], "peer_competitor_moments")

    def test_pending_filters_openim_bot_and_big_group_spam_keeps_at_me_and_vip(self):
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            with _build_synthetic_vault(Path(tmp), now) as store:
                res = scan_pending(store, since_ts=now - 48 * 3600, now=now)
                self.assertEqual(res["summary"]["filtered_openim_bots"], 1)
                priv_ids = {p["chat_id"] for p in res["private_pending"]}
                self.assertIn("vip_002@openim", priv_ids)
                self.assertNotIn("bot_001@openim", priv_ids)
                self.assertEqual(res["summary"]["groups_at_me"], 1)
                self.assertEqual(res["groups"]["at_me"][0]["chat_id"], "clientgroup@chatroom")
                self.assertEqual(res["summary"]["money_alarm"], 1)
                state_path = Path(tmp) / "pending-last.json"
                save_pending_state(state_path, {"window": {"until": now}, "private_pending": []})
                self.assertEqual(load_pending_state(state_path)["window"]["until"], now)

    def test_followup_dual_direction_deep_context_moments_and_payment_risk(self):
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            with _build_synthetic_vault(Path(tmp), now) as store:
                res = scan_followup(store, since_ts=now - 14 * 86400, context_msgs=10, now=now)
                self.assertEqual(res["config"]["context_msgs"], 25)
                self.assertTrue(res["warnings"])
                self.assertEqual(res["summary"]["filtered_openim_bots"], 1)
                self.assertEqual(res["summary"]["filtered_large_groups"], 1)

                by_id = {x["chat_id"]: x for x in res["leads"]}
                disq_by_id = {x["chat_id"]: x for x in res["disqualified"]}

                self.assertIn("wxid_transfer_alarm", by_id)
                self.assertEqual(by_id["wxid_transfer_alarm"]["stage"], "payment_risk")
                self.assertIn("wxid_lead_silent", by_id)
                self.assertEqual(by_id["wxid_lead_silent"]["stage"], "proposal_sent_silent")
                self.assertIn("vip_002@openim", by_id)
                self.assertEqual(by_id["vip_002@openim"]["stage"], "awaiting_reply")
                self.assertIn("wxid_peer_risk", disq_by_id)
                codes = [f["code"] for f in disq_by_id["wxid_peer_risk"]["risk_flags"]]
                # Must fire ONCE on incoming fake invoice ask (not twice on owner's refusal)
                self.assertEqual(codes.count("fake_invoice_request"), 1)
                self.assertIn("peer_competitor_moments", codes)

    def test_security_c0_control_byte_xxe_rejected(self):
        obfuscated = '<!DOC\x00TYPE foo [<!EN\x00TITY xxe SYSTEM "file:///etc/passwd">]><msg>&xxe;</msg>'
        self.assertIsNone(parse_xml_safe(obfuscated))

    def test_security_key_command_blocked_and_status_redacted(self):
        with self.assertRaises(SystemExit):
            _parser().parse_args(["key", "list"])
        with tempfile.TemporaryDirectory() as tmp:
            fake_cli = Path(tmp) / "fake-wx-cli"
            fake_cli.write_text(
                "#!/usr/bin/env python3\n"
                "print('Account: wxid_demo_secret_001 key=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef')\n",
                encoding="utf-8",
            )
            os.chmod(fake_cli, 0o700)
            old_bin = os.environ.get("WX_CLI_BIN")
            os.environ["WX_CLI_BIN"] = str(fake_cli)
            out_path = Path(tmp) / "status.json"
            try:
                rc = cli_main(["--redact-identifiers", "--json", "-o", str(out_path), "status"])
            finally:
                if old_bin is None:
                    os.environ.pop("WX_CLI_BIN", None)
                else:
                    os.environ["WX_CLI_BIN"] = old_bin
            self.assertEqual(rc, 0)
            mode = stat.S_IMODE(out_path.stat().st_mode)
            self.assertEqual(mode, 0o600)
            body = out_path.read_text(encoding="utf-8")
            self.assertNotIn("wxid_demo_secret_001", body)
            self.assertNotIn("0123456789abcdef0123456789abcdef", body)

    def test_redact_truncated_escaped_cjk_phones_and_fallback_names(self):
        data = {
            "chat_id": "custom_non_wxid_77",
            "chat": "custom_non_wxid_77",
            "alias": "my_custom_alias",
            "user_name": "legacy_uname",
            "talker": "legacy_talker",
            "fromusr": "legacy_fromusr",
            "transcationid": "9999888877776666",
            "chats": ["room_a@im.chatroom", "room_b@chatroom"],
            "dat_path": "/tmp/wxid_owner_0001/msg/attach/0123456789abcdef0123456789abcdef/2026-12/Img/abc.dat",
            "key_context": [{"sender": "custom_non_wxid_77", "text": "hello"}],
            "text": (
                'aeskey="0123456789abcdef] {"aeskey": \\"fedcba9876543210\\"} '
                "加我wxid_cjk123谢谢 群号98765@im.chatroom请进 客服888@kefu.openim联系 "
                "手机+8613812345678 和 139-0000-1111 和 137 2222 3333"
            ),
        }
        red = clean(data, identifiers=True)
        self.assertEqual(red["chat_id"], "[已脱敏]")
        self.assertEqual(red["chat"], "[已脱敏]")
        self.assertEqual(red["alias"], "[已脱敏]")
        self.assertEqual(red["user_name"], "[已脱敏]")
        self.assertEqual(red["talker"], "[已脱敏]")
        self.assertEqual(red["fromusr"], "[已脱敏]")
        self.assertEqual(red["transcationid"], "***6666")
        self.assertEqual(red["chats"], ["[已脱敏]", "[已脱敏]"])
        self.assertEqual(red["key_context"][0]["sender"], "[已脱敏]")
        self.assertNotIn("0123456789abcdef0123456789abcdef", red["dat_path"])
        self.assertNotIn("0123456789abcdef", red["text"])
        self.assertNotIn("fedcba9876543210", red["text"])
        self.assertNotIn("wxid_cjk123", red["text"])
        self.assertNotIn("@im.chatroom", red["text"])
        self.assertNotIn("@kefu.openim", red["text"])
        self.assertNotIn("13812345678", red["text"])
        self.assertNotIn("139-0000-1111", red["text"])
        self.assertNotIn("137 2222 3333", red["text"])
        self.assertIn("138****5678", red["text"])
        self.assertIn("139****1111", red["text"])
        self.assertIn("137****3333", red["text"])

    def test_wecom_account_classification(self):
        self.assertTrue(is_group_chat("12345@chatroom"))
        self.assertTrue(is_group_chat("98765@im.chatroom"))
        self.assertTrue(is_openim("bot@openim"))
        self.assertTrue(is_openim("support@kefu.openim"))
        self.assertTrue(is_system_account("@opencustomerservicemsg"))
        self.assertTrue(is_system_account("miniapp_123@app"))

    def test_zstd_multiframe_corrupt_and_surrogates(self):
        try:
            from compression import zstd as _zstd
        except ImportError:
            _zstd = None
        if _zstd is not None:
            multi = _zstd.compress(b"part1-") + _zstd.compress(b"part2")
            self.assertEqual(decode_blob(multi), "part1-part2")
        bad_zstd = b"\x28\xb5\x2f\xfd\x00\x00corrupt"
        self.assertEqual(decode_blob(bad_zstd), "[压缩消息无法解码]")
        surrogate = decode_blob("hi\ud800there")
        surrogate.encode("utf-8")  # must not raise UnicodeEncodeError
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "priv.txt"
            write_private_file(p, "safe\ud800text")
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_limits_overflow_nan_and_account_forwarding(self):
        self.assertEqual(format_ts(10**20), "")
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            with _build_synthetic_vault(Path(tmp), now) as store:
                self.assertEqual(store.read_unread(limit=0), [])
                self.assertEqual(store.read_favorites(limit=0), [])
                self.assertEqual(store.read_moments(limit=0), ("empty", []))
                self.assertEqual(scan_followup(store, since_ts=now - 14 * 86400, limit=0, now=now)["leads"], [])
                img_res = scan_images(store, None, "wxid_lead_silent", limit=0, source_root=Path(tmp))
                self.assertEqual(img_res["summary"]["total_image_msgs"], 0)

            # rooms.members scoped by --account
            scoped = read_room_members(Path(tmp), "ProjectGroup3", account="wxid_owner")
            self.assertEqual(len(scoped["groups"]), 1)

            # WxCli forwards --account and -- separator
            fake_cli = Path(tmp) / "echo-argv"
            fake_cli.write_text("#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
            os.chmod(fake_cli, 0o700)
            wx = WxCli(Settings(str(fake_cli), Path(tmp), 5, Path(tmp), account="wxid_acct_x"))
            q_argv = wx.query("-leading-dash", since="7d")
            self.assertIn("--account", q_argv)
            self.assertIn("wxid_acct_x", q_argv)
            self.assertEqual(q_argv[-2:], ["--", "-leading-dash"])

            # Invalid WXV_TIMEOUT / NaN / directory -o return exit code 2 cleanly (no unhandled exception)
            old_timeout = os.environ.get("WXV_TIMEOUT")
            os.environ["WXV_TIMEOUT"] = "not-a-number"
            try:
                self.assertEqual(cli_main(["status"]), 2)
            finally:
                if old_timeout is None:
                    os.environ.pop("WXV_TIMEOUT", None)
                else:
                    os.environ["WXV_TIMEOUT"] = old_timeout

            old_bin = os.environ.get("WX_CLI_BIN")
            os.environ["WX_CLI_BIN"] = str(fake_cli)
            try:
                self.assertEqual(cli_main(["status", "-o", tmp]), 2)
            finally:
                if old_bin is None:
                    os.environ.pop("WX_CLI_BIN", None)
                else:
                    os.environ["WX_CLI_BIN"] = old_bin

    def test_followup_balanced_quota_and_broadcast_promo_tail_filter(self):
        # 1. Balanced quota keeps payment_risk + awaiting_reply + proposal_sent_silent visible together
        synthetic = []
        for i in range(5):
            synthetic.append({"stage": "payment_risk", "score": 100, "last_message_ts": 1000 + i})
        for i in range(45):
            synthetic.append({"stage": "awaiting_reply", "score": 80, "last_message_ts": 1000 + i})
        for i in range(30):
            synthetic.append({"stage": "proposal_sent_silent", "score": 78, "last_message_ts": 1000 + i})
        for i in range(10):
            synthetic.append({"stage": "delivered_silent", "score": 40, "last_message_ts": 1000 + i})

        picked = _select_balanced_leads(synthetic, 50)
        self.assertEqual(len(picked), 50)
        counts = {}
        for p in picked:
            counts[p["stage"]] = counts.get(p["stage"], 0) + 1
        self.assertEqual(counts["payment_risk"], 5)
        self.assertGreaterEqual(counts["awaiting_reply"], 15)
        self.assertGreaterEqual(counts["proposal_sent_silent"], 15)
        self.assertGreaterEqual(counts["delivered_silent"], 5)

        # 2. Broadcast promo tail filtered even if ME replied earlier in history
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            store = _build_synthetic_vault(Path(tmp), now)
            c_con = sqlite3.connect(store.db_storage / "contact/contact.db")
            c_con.execute("INSERT INTO contact VALUES (9, 'wxid_promo_helper', '', 'PromoHelper', 'PromoHelper', 1)")
            c_con.commit()
            c_con.close()

            s_con = sqlite3.connect(store.db_storage / "session/session.db")
            s_con.execute(
                "INSERT INTO SessionTable VALUES (?,?,?,?,?,?,?)",
                ("wxid_promo_helper", 1, "双十二年终最后返场！少量补录名额", now - 1800, now - 1800, 0, "wxid_promo_helper"),
            )
            s_con.commit()
            s_con.close()

            m_con = sqlite3.connect(store.db_storage / "message/message_0.db")
            m_con.execute("INSERT INTO Name2Id(rowid, user_name) VALUES (9, 'wxid_promo_helper')")
            tp = message_table_name("wxid_promo_helper")
            m_con.execute(
                f'CREATE TABLE "{tp}" (local_id INTEGER, server_id INTEGER, local_type INTEGER, create_time INTEGER, sort_seq INTEGER, real_sender_id INTEGER, message_content TEXT, packed_info_data BLOB)'
            )
            m_con.executemany(
                f'INSERT INTO "{tp}" VALUES (?,?,?,?,?,?,?,NULL)',
                [
                    (1, 901, 1, now - 10 * 86400, 1, 1, "好的谢谢，多少钱"),
                    (2, 902, 1, now - 3600, 2, 9, "双十二返场补录！签合同+开发票，支持对公/报销"),
                    (3, 903, 1, now - 1800, 3, 9, "双十二年终最后返场！少量补录名额，报名截止明晚！"),
                ],
            )
            m_con.commit()
            m_con.close()

            with store:
                res = scan_followup(store, since_ts=now - 14 * 86400, now=now)
                lead_ids = {x["chat_id"] for x in res["leads"]}
                self.assertNotIn("wxid_promo_helper", lead_ids)
                self.assertIn("matched_by_stage", res["summary"])
                self.assertIn("leads_matched_total", res["summary"])


if __name__ == "__main__":
    unittest.main()
