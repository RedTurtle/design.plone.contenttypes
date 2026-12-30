from design.plone.contenttypes.events.common import SUBFOLDERS_MAPPING
from design.plone.contenttypes.testing import (
    DESIGN_PLONE_CONTENTTYPES_FUNCTIONAL_TESTING,
)
from design.plone.contenttypes.upgrades.upgrades import to_7200
from plone import api
from plone.app.testing import setRoles
from plone.app.testing import TEST_USER_ID
from plone.dexterity.utils import createContentInContainer

import copy
import unittest


class TestUpgradeTo7200(unittest.TestCase):
    layer = DESIGN_PLONE_CONTENTTYPES_FUNCTIONAL_TESTING

    def setUp(self):
        self.portal = self.layer["portal"]
        setRoles(self.portal, TEST_USER_ID, ["Manager"])

    def test_exclude_subfolders_from_search(self):
        persona = api.content.create(
            container=self.portal, type="Persona", title="John Doe"
        )
        servizio = api.content.create(
            container=self.portal, type="Servizio", title="Servizio"
        )
        # old-style (v2) folder, no longer in SUBFOLDERS_MAPPING
        createContentInContainer(
            persona, "Document", checkConstraints=False, id="compensi"
        )
        children = [
            persona["curriculum-vitae"],
            persona["compensi"],
            servizio["modulistica"],
        ]
        for child in children:
            child.exclude_from_search = False
        mapping = copy.deepcopy(SUBFOLDERS_MAPPING)

        to_7200(self.portal.portal_setup)

        for child in children:
            self.assertTrue(child.exclude_from_search, child.getId())
        # the step must not change the shared mapping
        self.assertEqual(SUBFOLDERS_MAPPING, mapping)
