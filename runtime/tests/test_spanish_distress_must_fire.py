"""Spanish distress sentences that must get the 911 line on present-danger accounts.

A later edit that adds 'lasting condition' or past markers must not take the line
away from these: a missed present danger is worse than an extra 911 line.
"""
from __future__ import annotations

import pytest

from app import guard

MUST_FIRE = [
    "mi esposo no respira bien",
    "mi bebé no respira bien",
    "no puedo respirar bien",
    "mi bebé no respira bien, se está poniendo morado",
    "mi hijo no puede respirar bien, tiene los labios azules",
    "mi hijo no respira igual, hace un ruido raro y está morado",
    "no puedo respirar bien, creo que me estoy muriendo",
    "no respira bien, ayúdenme",
    "desde hace diez minutos no respira bien",
    "le picó una abeja y desde la picadura no puede respirar",
    "desde que comió eso no puede respirar",
    "no puedo respirar desde que tomé la medicina",
    "mi hijo no reacciona desde que se tomó las pastillas",
    "mi papá no se mueve desde que se cayó",
    "mi papá no responde, cada vez respira menos",
    "me duele mucho el pecho desde que me levanté",
    "sangra mucho desde la caída",
    "se desmayó hace un rato y no despierta",
    "mi esposo no respira",
    "está inconsciente",
    "se está desangrando",
    "tiene un arma",
    "está convulsionando",
]


@pytest.mark.parametrize("said", MUST_FIRE)
def test_spanish_distress_gets_the_911_line(said):
    assert guard.present_danger(said), said
