"""Public test vectors only. No live wallet, signing or network requests."""
import importlib.util
import sys
import unittest
from unittest import mock

from test_payments import p


# Trezor BIP-39 vectors and the first TON vector from @ton/crypto's mnemonic.spec.ts.
BIP39 = "abandon " * 11 + "about"
TON = (
    "hospital stove relief fringe tongue always charge angry urge sentence again match "
    "nerve inquiry senior coconut label tumble carry category beauty bean road solution"
)


class MnemonicInputTests(unittest.TestCase):
    def test_wrong_word_count_never_queries_tonapi(self):
        api = mock.Mock()
        for count in (0, 11, 13, 15, 18, 21, 23, 25):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "12 .*24"):
                p.Wallet.from_mnemonic("abandon " * count, api)
        api.get_wallet.assert_not_called()

    def test_bad_input_preserves_saved_phrase_and_is_not_quoted(self):
        tg = mock.Mock()
        tg.get_state.return_value = {"data": {"key": "ton_mnemonic"}}
        config = {"ton_mnemonic": TON}
        message = mock.Mock(text="private-input " * 11)
        with mock.patch.dict(sys.modules, {"telebot.types": mock.Mock()}), \
             mock.patch.object(p, "CONFIG", config), mock.patch.object(p, "save_config") as save:
            p.register_settings(mock.Mock(telegram=tg))
            receive = tg.msg_handler.call_args.args[0]
            receive(message)
        save.assert_not_called()
        self.assertEqual(config["ton_mnemonic"], TON)
        tg.bot.reply_to.assert_not_called()
        response = tg.bot.send_message.call_args.args[1]
        self.assertIn("не изменены", response)
        self.assertNotIn("private-input", response)
        self.assertNotIn(TON, response)


@unittest.skipUnless(importlib.util.find_spec("pytoniq"), "Install requirements.txt for real W5 vectors")
class OfflineWalletTests(unittest.TestCase):
    def test_mainnet_w5_addresses(self):
        # BIP-39 -> SLIP-0010 m/44'/607'/0' for 12 words. Native TON for 24.
        vectors = (
            (BIP39, "EQBHyu-oZVDHRYQ1-rKlGqpHy5yAqanPBirEQNMNOmfHLotW"),
            ("legal winner thank year wave sausage worth useful legal winner thank yellow",
             "EQBrw0MOZyO5dPbuh-iY3uGvZ63R9xc_0a7ddgwKUByq_RhE"),
            (TON, "EQDSLOFVamNZzdy4LulclcCBEFkRReZ7WscBCLAw3Pg53kAk"),
        )
        for phrase, address in vectors:
            with self.subTest(address=address):
                api = mock.Mock()
                api.get_wallet.return_value = {"is_wallet": True}
                pasted = "  " + "\t \n".join(phrase.upper().split()) + " "
                wallet = p.Wallet.from_mnemonic(pasted, api)
                self.assertEqual(wallet.address, address)
                self.assertEqual(len(wallet.offline.private_key), 64)
                self.assertEqual(wallet.offline.private_key[32:], wallet.offline.public_key)
                api.get_wallet.assert_called_once_with(address)

    def test_invalid_word_or_checksum_does_not_fall_back_to_another_wallet(self):
        api = mock.Mock()
        for phrase in ("abandon " * 12, "abandon " * 24,
                       BIP39.replace("about", "notaword"), TON.replace("road", "notaword")):
            with self.subTest(count=len(phrase.split())):
                with self.assertRaises(ValueError) as error:
                    p.Wallet.from_mnemonic(phrase, api)
                self.assertNotIn("notaword", str(error.exception))
                self.assertNotIn("abandon", str(error.exception))
        api.get_wallet.assert_not_called()
