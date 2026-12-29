from design.plone.contenttypes.testing import (
    DESIGN_PLONE_CONTENTTYPES_FUNCTIONAL_TESTING,
)
from design.plone.contenttypes.upgrades.to_7001 import create_incarico_for_persona
from plone import api
from plone.app.testing import setRoles
from plone.app.testing import TEST_USER_ID
from plone.namedfile.file import NamedBlobFile
from plone.namedfile.file import NamedBlobImage
from plone.namedfile.file import NamedImage

import base64
import unittest

GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


class TestUpgradeTo7001(unittest.TestCase):
    layer = DESIGN_PLONE_CONTENTTYPES_FUNCTIONAL_TESTING

    def setUp(self):
        self.portal = self.layer["portal"]
        setRoles(self.portal, TEST_USER_ID, ["Manager"])

    def test_create_incarico_with_atto_nomina(self):
        persona = api.content.create(
            container=self.portal, type="Persona", title="John Doe"
        )
        persona.ruolo = "Consigliere"
        persona.atto_nomina = NamedBlobFile(
            data=b"%PDF-1.4", filename="atto.pdf", contentType="application/pdf"
        )
        api.content.transition(obj=persona, transition="publish")

        create_incarico_for_persona(None)

        incarico = persona["incarichi"]["consigliere"]
        atto = incarico["atto-di-nomina"]
        self.assertEqual(atto.portal_type, "Documento")
        self.assertEqual(atto.title, "Atto di nomina")
        self.assertEqual(api.content.get_state(atto), "published")
        self.assertIn("multimedia", atto)
        self.assertEqual(atto["atto-di-nomina"].file_principale.data, b"%PDF-1.4")
        self.assertEqual(incarico.atto_nomina[0].to_object, atto)
        # the restriction on Incarico is still in place
        self.assertEqual(incarico.allowedContentTypes(), [])

    def test_create_incarico_with_legacy_foto_persona(self):
        """foto_persona was a NamedImage before 7300: versioning needs a blob"""
        persona = api.content.create(
            container=self.portal, type="Persona", title="John Doe"
        )
        persona.foto_persona = NamedImage(
            data=GIF, filename="foto.gif", contentType="image/gif"
        )

        create_incarico_for_persona(None)

        self.assertEqual(len(persona["incarichi"].values()), 1)
        self.assertIsInstance(persona.foto_persona, NamedBlobImage)
        self.assertEqual(persona.foto_persona.data, GIF)
        self.assertEqual(persona.foto_persona.filename, "foto.gif")
