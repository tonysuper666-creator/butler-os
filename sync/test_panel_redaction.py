"""Exercise the two standalone text exporters with synthetic credentials."""
import os
import runpy
import tempfile
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import patch


class PanelRedaction(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.dict(os.environ, BUTLER_SYNC_CACHE_DIR=tmp):
            cls.exporters = [runpy.run_path(str(directory / module))[name] for module, name in
                             (("butler_sync.py", "redact_text"), ("relay_common.py", "redact"))]

    def check_both(self, raw, expected):
        for redact in self.exporters:
            with self.subTest(exporter=redact.__name__, raw=raw):
                self.assertEqual(redact(raw), expected)

    def test_spoken_password_with_different_count_and_digit(self):
        self.check_both("密码是四个七", "密码是[已隐藏]")
        self.check_both("分成四个七人组", "分成四个七人组")

    def test_spoken_digit_sequence(self):
        self.check_both("密码是 七七七七", "密码是 [已隐藏]")
        self.check_both("密码：一二三四五六。", "密码：[已隐藏]。")
        self.check_both("口令为幺〇2三", "口令为[已隐藏]")
        self.check_both("密码提示请参看一二三四节", "密码提示请参看一二三四节")

    def test_split_spoken_digit_sequence(self):
        self.check_both("密码是一二 三四", "密码是[已隐藏]")
        self.check_both("口令：七 七 七 七。", "口令：[已隐藏]。")
        for newline in ("\n", "\r\n"):
            self.check_both("密码是七七" + newline + "七七", "密码是[已隐藏]")
            self.check_both("口令为 幺〇2三 " + newline + "\t四五，已记录", "口令为 [已隐藏]，已记录")
        self.check_both("密码说明见一二 三四节", "密码说明见一二 三四节")
        self.check_both("口令：一 二 三人一组", "口令：一 二 三人一组")
        self.check_both("密码为1234abcd", "密码为[已隐藏]")

    def test_split_key_with_chinese_label(self):
        self.check_both("密钥=TESTONE TESTTWO", "密钥=[已隐藏]")
        self.check_both("测试密钥：TESTONE\n  TESTTWO", "测试密钥：[已隐藏]")
        self.check_both("请轮换密钥并记录日期", "请轮换密钥并记录日期")

    def test_whitespace_at_each_spoken_digit_boundary(self):
        for a, b, c in product(("", " ", "\t", "\u3000", "\n", "\r\n"), repeat=3):
            self.check_both(f"口令为幺{a}〇{b}2{c}三，已记录", "口令为[已隐藏]，已记录")

    def test_punctuation_and_fullwidth_spoken_digits(self):
        for value in ("一、二、三、四", "一二，三四", "１ ２ ３ ４", "１, 二、\n３，\t四"):
            self.check_both("密码是" + value, "密码是[已隐藏]")
        self.check_both("口令：一、二，三人一组", "口令：一、二，三人一组")
        self.check_both("密码说明见一、二、三、四节", "密码说明见一、二、三、四节")
        self.check_both("密码是一 二 三 四个数字", "密码是[已隐藏]个数字")

    def test_spoken_digits_after_a_password_prefix(self):
        self.check_both("密码是 abcd 一二三四", "密码是 [已隐藏]")
        self.check_both("口令为ab 一、２X，已记录", "口令为[已隐藏]，已记录")
        self.check_both("密码是abcd，请核对", "密码是[已隐藏]，请核对")
        self.check_both("密码是abcd 四个七", "密码是[已隐藏] [已隐藏]")
        self.check_both("密码是abcd，四个人核对", "密码是[已隐藏]，四个人核对")

    def test_semicolon_middot_slash_split_spoken_digits(self):
        self.check_both("密码是一；二；三；四", "密码是[已隐藏]")
        self.check_both("密码是一·二·三·四", "密码是[已隐藏]")
        self.check_both("密码是1/2/3/4", "密码是[已隐藏]")
        for value in (
            "1;2;3;4",
            "1·2·3·4",
            "一/二/三/四",
            "1 / 2 / 3 / 4",
            "一； 二； 三； 四",
            "一·二·三·四·五·六",
            "一；二·三/四",
            "一二；三四",
            "１；２；３；４",
            "１／２／３／４",
            "一・二・三・四",
            "一•二•三•四",
            "1234/5678",
            "1234abcd",
            "123a",
            "abcd1234",
        ):
            self.check_both("密码是" + value, "密码是[已隐藏]")
        self.check_both("口令：四;三;二;一", "口令：[已隐藏]")
        self.check_both("密码为 1 / 2 / 3 / 4 谢谢", "密码为 [已隐藏] 谢谢")
        self.check_both("密码是一；二；三；四；请核对", "密码是[已隐藏]；请核对")
        self.check_both("密码是1234；请核对", "密码是[已隐藏]；请核对")
        self.check_both("口令：1/2/3/4，不要外传", "口令：[已隐藏]，不要外传")
        self.check_both("密码是一·二·三·四。", "密码是[已隐藏]。")
        self.check_both("密码是一；二；三；四个数字", "密码是[已隐藏]个数字")
        self.check_both("口令：一；二；三人一组", "口令：一；二；三人一组")
        self.check_both("密码：1/2/3", "密码：1/2/3")
        self.check_both("密码说明见一；二；三；四节", "密码说明见一；二；三；四节")
        self.check_both("密码提示请参看1/2/3/4节", "密码提示请参看1/2/3/4节")

    def test_short_latin_fragments_then_spoken_digits(self):
        self.check_both("密码是 ab cd 一二三四", "密码是 [已隐藏]")
        self.check_both("密码是 a b 七七七七", "密码是 [已隐藏]")
        self.check_both("口令：x y 1 2 3 4", "口令：[已隐藏]")
        self.check_both("密码是 ab cd 一二 三四 请记住", "密码是 [已隐藏] 请记住")
        self.check_both("密码是 ab cd 一二三四。", "密码是 [已隐藏]。")
        for value in ("１２３４", "一、二、三、四", "一二\n三四", "１；2·三/四"):
            self.check_both("密码是 ab cd " + value + "，已记录", "密码是 [已隐藏]，已记录")
        self.check_both("密码是 ab 一、二、三、四", "密码是 [已隐藏]")
        self.check_both("密码是 ab 1 2", "密码是 [已隐藏]")

    def test_short_fragments_without_digits_or_too_short_stay(self):
        self.check_both("密码是 ab cd", "密码是 ab cd")
        self.check_both("密码 is not set", "密码 is not set")
        self.check_both("密码是 ab 1", "密码是 ab 1")

    def test_short_fragments_before_spoken_repeat(self):
        self.check_both("密码是 ab cd 四个七", "密码是 ab cd [已隐藏]")
        self.check_both("密码是 ab cd 三个八", "密码是 ab cd [已隐藏]")
        self.check_both("密码是四个七", "密码是[已隐藏]")
        self.check_both("密码是 ab cd 四 个 七", "密码是 ab cd [已隐藏]")
        self.check_both("密码是 ab cd 四个人", "密码是 ab cd 四个人")

    def test_long_first_fragment_keeps_old_behavior(self):
        self.check_both("密码是 abcd efgh", "密码是 [已隐藏] efgh")

    def test_space_inside_key(self):
        self.check_both("secret=TESTONE TESTTWO", "secret=[已隐藏]")
        self.check_both('secret="TESTONE TESTTWO" 已配置', "secret=[已隐藏] 已配置")
        self.check_both('secret=TESTONE TESTTWO password="NEXT VALUE"', "secret=[已隐藏] password=[已隐藏]")

    def test_wrapped_key(self):
        for newline in ("\n", "\r\n", " \r\n"):
            self.check_both("api_key=TESTONE" + newline + "  TESTTWO", "api_key=[已隐藏]")

    def test_subscription_url(self):
        self.check_both("订阅 https://example.invalid/sub/DEMOONLY", "订阅 [订阅链接已隐藏]")
        self.check_both("https://example.invalid/api/v1/client/subscribe?token=DEMOONLY", "[订阅链接已隐藏]")
        self.check_both("文档 https://example.invalid/help", "文档 https://example.invalid/help")
