from AccessControl.unauthorized import Unauthorized
from Acquisition import aq_inner
from collective.volto.enhancedlinks.interfaces import IEnhancedLinksEnabled
from design.plone.contenttypes.interfaces import IDesignPloneContenttypesLayer
from design.plone.contenttypes.interfaces.servizio import IServizio
from plone import api
from plone.app.contenttypes.utils import replace_link_variables_by_paths
from plone.app.uuid.utils import uuidToObject
from plone.app.uuid.utils import uuidToURL
from plone.base.utils import human_readable_size
from plone.dexterity.interfaces import IDexterityContent
from plone.namedfile.interfaces import INamedFileField
from plone.namedfile.interfaces import INamedImageField
from plone.restapi.interfaces import IBlockFieldSerializationTransformer
from plone.restapi.interfaces import IFieldSerializer
from plone.restapi.interfaces import ISerializeToJsonSummary
from plone.restapi.serializer.converters import json_compatible
from plone.restapi.serializer.dxfields import DefaultFieldSerializer
from plone.restapi.serializer.dxfields import (
    ImageFieldSerializer as BaseImageFieldSerializer,
)
from zope.component import adapter
from zope.component import getMultiAdapter
from zope.component import subscribers
from zope.globalrequest import getRequest
from zope.interface import implementer
from zope.schema.interfaces import IList
from zope.schema.interfaces import ISourceText
from zope.schema.interfaces import ITextLine

import json
import re

# Workaround: remove it when collective.exportimport marks the request before
# the browser layers: collective/collective.exportimport#298 (CHANGES.rst, 6.4.1).
try:
    from collective.exportimport.interfaces import IBase64BlobsMarker
    from collective.exportimport.interfaces import IPathBlobsMarker
    from collective.exportimport.serializer import FileFieldSerializerWithBlobPaths
    from collective.exportimport.serializer import FileFieldSerializerWithBlobs
    from collective.exportimport.serializer import ImageFieldSerializerWithBlobPaths
    from collective.exportimport.serializer import ImageFieldSerializerWithBlobs
except ImportError:
    EXPORT_FILE_SERIALIZERS = EXPORT_IMAGE_SERIALIZERS = ()
else:
    EXPORT_FILE_SERIALIZERS = (
        (IBase64BlobsMarker, FileFieldSerializerWithBlobs),
        (IPathBlobsMarker, FileFieldSerializerWithBlobPaths),
    )
    EXPORT_IMAGE_SERIALIZERS = (
        (IBase64BlobsMarker, ImageFieldSerializerWithBlobs),
        (IPathBlobsMarker, ImageFieldSerializerWithBlobPaths),
    )

RESOLVEUID_RE = re.compile(".*?/resolve[Uu]id/([^/]*)/?(.*)$")
KEYS_WITH_URL = ["linkUrl", "navigationRoot", "showMoreLink"]


def export_serializer(serializers, field, context, request):
    """The collective.exportimport serializer, during its exports with blobs.

    collective.exportimport marks the request after our browser layer, so
    the serializers below, registered for the layer, would win over its own:
    the export would have download urls instead of the blobs.
    """
    for marker, factory in serializers:
        if marker.providedBy(request):
            return factory(field, context, request)
    return None


@implementer(IFieldSerializer)
@adapter(ISourceText, IDexterityContent, IDesignPloneContenttypesLayer)
class SourceTextSerializer(DefaultFieldSerializer):
    def __call__(self):
        value = super().__call__()
        if self.field.getName() == "search_sections":
            return json.dumps(serialize_data(context=self.context, json_data=value))
        return value


@implementer(IFieldSerializer)
@adapter(IList, IServizio, IDesignPloneContenttypesLayer)
class TempiEScadenzeValueSerializer(DefaultFieldSerializer):
    def __call__(self):
        value = super().__call__()

        patched_timeline = []
        if self.field.getName() == "timeline_tempi_scadenze" and value:
            for entry in value:
                patched_timeline.append(entry)
            return json_compatible(patched_timeline)
        return value


@adapter(INamedFileField, IDexterityContent, IDesignPloneContenttypesLayer)
class FileFieldViewModeSerializer(DefaultFieldSerializer):
    """
    Override the basic DX serializer to:
        - handle the visualize file functionality
        - add getObjSize info
    """

    def __call__(self):
        serializer = export_serializer(
            EXPORT_FILE_SERIALIZERS, self.field, self.context, self.request
        )
        if serializer is not None:
            return serializer()

        namedfile = self.field.get(self.context)
        if namedfile is None:
            return

        url = "/".join(
            (
                self.context.absolute_url(),
                self.get_file_view_mode(namedfile.contentType),
                self.field.__name__,
            )
        )
        size = namedfile.getSize()
        result = {
            "filename": namedfile.filename,
            "content-type": namedfile.contentType,
            "size": size,
            "download": url,
        }
        if IEnhancedLinksEnabled.providedBy(self.context):
            result.update(
                {
                    "getObjSize": human_readable_size(size),
                    "enhanced_links_enabled": True,
                }
            )

        return json_compatible(result)

    def get_file_view_mode(self, content_type):
        """Pdf view depends on the visualize_files property in the aq_chain"""
        if self.context and "pdf" in content_type:
            if getattr(aq_inner(self.context), "visualize_files", None):
                return "@@display-file"

        return "@@download"


@adapter(INamedImageField, IDexterityContent, IDesignPloneContenttypesLayer)
class ImageFieldSerializer(BaseImageFieldSerializer):
    def __call__(self):
        serializer = export_serializer(
            EXPORT_IMAGE_SERIALIZERS, self.field, self.context, self.request
        )
        if serializer is not None:
            return serializer()

        result = super().__call__()
        if result and IEnhancedLinksEnabled.providedBy(self.context):
            result.update(
                {
                    "getObjSize": human_readable_size(result["size"]),
                    "enhanced_links_enabled": True,
                }
            )
        return result


def serialize_data(context, json_data, show_children=False):
    request = getRequest()
    if not json_data:
        return ""
    data = json.loads(json_data)
    for root in data:
        for tab in root.get("items", []):
            for key in KEYS_WITH_URL:
                value = tab.get(key, [])
                if value:
                    serialized = []
                    for uid in value:
                        try:
                            item = api.content.get(UID=uid)
                        except Unauthorized:
                            # private item and user can't see it
                            continue
                        if not item:
                            continue
                        summary = getMultiAdapter(
                            (item, request), ISerializeToJsonSummary
                        )()
                        if summary:
                            # serializer doesn't return uid
                            summary["UID"] = uid
                            if show_children:
                                summary["items"] = get_item_children(item)
                            serialized.append(summary)
                    tab[key] = serialized
            fix_blocks(context=context, tab=tab)
    return json_compatible(data)


def fix_blocks(context, tab):
    request = getRequest()
    blocks = tab.get("blocks", {})
    if blocks:
        for id, block_value in blocks.items():
            block_type = block_value.get("@type", "")
            handlers = []
            for h in subscribers(
                (context, request),
                IBlockFieldSerializationTransformer,
            ):
                if h.block_type == block_type or h.block_type is None:
                    handlers.append(h)
            for handler in sorted(handlers, key=lambda h: h.order):
                block_value = handler(block_value)

            blocks[id] = block_value


def get_item_children(item):
    path = "/".join(item.getPhysicalPath())
    query = {
        "path": {"depth": 1, "query": path},
        "sort_on": "getObjPositionInParent",
        "exclude_from_nav": False,
    }
    brains = api.content.find(**query)
    return [
        getMultiAdapter((brain, getRequest()), ISerializeToJsonSummary)()
        for brain in brains
    ]


@adapter(ITextLine, IServizio, IDesignPloneContenttypesLayer)
class ServizioTextLineFieldSerializer(DefaultFieldSerializer):
    PERMISSION_TO_CHECK = "View"
    CHECK_CONTENT_TYPE = None

    def __call__(self):
        value = self.get_value()
        if self.field.getName() != "canale_digitale_link" or not value:
            return super().__call__()

        path = replace_link_variables_by_paths(context=self.context, url=value)
        match = RESOLVEUID_RE.match(path)
        if match:
            uid, suffix = match.groups()
            # We made this check 'cause DTD asks to avoid an unauthorized page,
            # just for the "unauthorized" label on it. If the user is anonymous,
            # we redirect him to the login page; /login has a more friendly message
            if api.user.is_anonymous():
                target = uuidToObject(uid, unrestricted=True)
                if target:
                    value = target.absolute_url()
                    if (
                        self.CHECK_CONTENT_TYPE
                        and target.portal_type != self.CHECK_CONTENT_TYPE
                    ):
                        return json_compatible(value)

                    if not api.user.has_permission(
                        self.PERMISSION_TO_CHECK, obj=target
                    ):
                        value = f"{value}/login"
                else:
                    value = uuidToURL(uid)
            else:
                value = uuidToURL(uid)
        else:
            portal = getMultiAdapter(
                (self.context, self.context.REQUEST), name="plone_portal_state"
            ).portal()
            ref_obj = portal.restrictedTraverse(path, None)
            if ref_obj:
                value = ref_obj.absolute_url()

        return json_compatible(value)
