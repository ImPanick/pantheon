# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether a line only looks, and whether it is one left to a person, is said of
what the device would do with it: a word cut short is the word, and a name is
never an option (`src/console_words.py`)."""
import pytest

from src import console_words as CW


@pytest.mark.parametrize("line", ["def username ops", "defa ip ssh", "defaul int ma1", "default interface Management1", "int m0",
                                  "interface range Et1 - 2 , m1"])
def test_a_word_cut_short_is_the_word(line):
    assert CW.never(line), line


@pytest.mark.parametrize("line", ["default interface Ethernet1", "defa int Et1", "description default", "interface Ethernet1",
                                  "name m1", "deny ip any any"])
def test_an_ordinary_line_stays_one(line):
    assert CW.never(line) is None, CW.never(line)


@pytest.mark.parametrize("line", ["systemctl status -Hops@db1", "systemctl is-active -M.host", "ping -c 1 -f", "zpool status -x",
                                  "ip addr show -batch", "journalctl -u -f"])
def test_what_stands_where_a_name_goes_is_no_option(line):
    assert not CW.look("unix", line)


@pytest.mark.parametrize("line", ["systemctl status nginx", "systemctl status getty@tty1.service --no-pager", "ping -c 3 db-1.lan",
                                  "zpool status tank", "ip addr show dev eth0", "ip -br a", "journalctl -u nginx -n 50 --no-pager",
                                  "systemctl --failed --no-pager"])
def test_a_plain_question_still_looks(line):
    assert CW.look("unix", line)
