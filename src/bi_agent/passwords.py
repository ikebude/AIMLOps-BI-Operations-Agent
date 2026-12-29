"""Passwords people guess first. Long enough is not enough when it is "password123".

Follows NIST SP 800-63B: a minimum length, no composition rules, and a check against values known
to be common or tied to the account. The list is short on purpose: the most used passwords of ten
characters or more, plus Nigerian favourites.
"""

from __future__ import annotations

from typing import Optional

COMMON = frozenset("""
password1 password12 password123 password1234 passw0rd123 p@ssword123 1234567890 0123456789 12345678910
0987654321 1111111111 0000000000 1234512345 1122334455 1q2w3e4r5t 1qaz2wsx3edc qwertyuiop qwerty1234 qwerty12345
asdfghjkl1 zxcvbnm123 abcdefghij abcd123456 abc1234567 iloveyou12 iloveyou123 sunshine12 sunshine123 princess12
princess123 football12 football123 baseball123 superman123 batman1234 letmein123 welcome123 welcome1234 admin12345
administrator changeme123 trustno1234 monkey12345 dragon12345 master12345 starwars123 whatever123 computer123
internet123 freedom123 michael123 jennifer123 chocolate1 chocolate123 blessing123 blessed123 godisgood godisgood1
godisgood123 jesus12345 jesuschrist jesus123456 jesusislord nigeria123 nigeria1234 naija12345 naija123456 lagos12345
lagos123456 abuja12345 chelsea123 arsenal123 manchester123 manutd1234 barcelona123 liverpool123 realmadrid
mummy12345 mummy123456 daddy12345 favour1234 favour12345 success123 success1234 victory123 goodluck123
mypassword mypassword1 mypassword123 thepassword yourpassword
""".split())


def problem(password: str, email: Optional[str] = None, workspace: Optional[str] = None) -> Optional[str]:
    """A plain reason the password is too easy to guess, or None when it is fine."""
    low = password.lower()
    if low in COMMON or low.rstrip("!.") in COMMON:
        return "That password is one of the most common ones. Choose something less easy to guess."
    if len(set(low)) <= 2:
        return "That password repeats the same characters. Choose something less easy to guess."
    for word in ((email or "").split("@")[0], workspace or ""):
        word = "".join(ch for ch in word.lower() if ch.isalnum())
        if len(word) >= 4 and word in "".join(ch for ch in low if ch.isalnum()):
            return "Don't use your email name or business name in your password."
    return None
