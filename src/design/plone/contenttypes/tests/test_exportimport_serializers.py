from design.plone.contenttypes.interfaces import IDesignPloneContenttypesLayer
from design.plone.contenttypes.testing import (
    DESIGN_PLONE_CONTENTTYPES_INTEGRATION_TESTING,
)
from plone import api
from plone.app.testing import setRoles
from plone.app.testing import TEST_USER_ID
from plone.namedfile.file import NamedBlobFile
from plone.namedfile.file import NamedBlobImage
from plone.restapi.interfaces import IFieldSerializer
from unittest import mock
from zope.component import getMultiAdapter
from zope.interface import alsoProvides

import base64
import os
import unittest

try:
    from collective.exportimport.interfaces import IBase64BlobsMarker
    from collective.exportimport.interfaces import IPathBlobsMarker
except ImportError:
    IBase64BlobsMarker = IPathBlobsMarker = None


@unittest.skipIf(IBase64BlobsMarker is None, "collective.exportimport not installed")
class ExportImportSerializersTest(unittest.TestCase):
    """Our file and image serializers make way for collective.exportimport's.

    The export view of collective.exportimport marks the request after its
    browser layers, as done here, so our serializers would win over its own.
    """

    layer = DESIGN_PLONE_CONTENTTYPES_INTEGRATION_TESTING

    def setUp(self):
        self.portal = self.layer["portal"]
        self.request = self.layer["request"]
        setRoles(self.portal, TEST_USER_ID, ["Manager"])
        alsoProvides(self.request, IDesignPloneContenttypesLayer)

        filename = os.path.join(os.path.dirname(__file__), "example.png")
        with open(filename, "rb") as f:
            self.png = f.read()
        self.image = api.content.create(
            container=self.portal,
            type="Image",
            title="Image",
            image=NamedBlobImage(self.png, filename="example.png"),
        )
        self.file = api.content.create(
            container=self.portal,
            type="File",
            title="File",
            file=NamedBlobFile(b"some data", filename="file.txt"),
        )

    def serialize(self, obj, fieldname):
        field = obj.getTypeInfo().lookupSchema()[fieldname]
        return getMultiAdapter((field, obj, self.request), IFieldSerializer)()

    def test_without_export_marker_serialize_download_urls(self):
        image = self.serialize(self.image, "image")
        self.assertIn("@@images/image", image["download"])
        self.assertNotIn("data", image)

        file = self.serialize(self.file, "file")
        self.assertIn("@@download/file", file["download"])
        self.assertNotIn("data", file)

    def test_base64_marker_serialize_blob_data(self):
        alsoProvides(self.request, IBase64BlobsMarker)

        image = self.serialize(self.image, "image")
        self.assertEqual(image["encoding"], "base64")
        self.assertEqual(base64.b64decode(image["data"]), self.png)

        file = self.serialize(self.file, "file")
        self.assertEqual(file["encoding"], "base64")
        self.assertEqual(base64.b64decode(file["data"]), b"some data")

    # the DemoStorage of the tests cannot give the path of a blob
    @mock.patch(
        "collective.exportimport.serializer.get_dx_blob_path",
        return_value="0x00/0x01/0x02.blob",
    )
    def test_path_marker_serialize_blob_paths(self, get_dx_blob_path):
        alsoProvides(self.request, IPathBlobsMarker)

        image = self.serialize(self.image, "image")
        self.assertEqual(image["blob_path"], "0x00/0x01/0x02.blob")
        self.assertNotIn("download", image)

        file = self.serialize(self.file, "file")
        self.assertEqual(file["blob_path"], "0x00/0x01/0x02.blob")
        self.assertNotIn("download", file)
