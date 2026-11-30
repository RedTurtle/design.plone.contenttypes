from datetime import timedelta
from DateTime import DateTime
from dateutil import rrule
from pkg_resources import get_distribution
from pkg_resources import parse_version
from plone.app.event.base import _get_compare_attr
from plone.app.event.base import _obj_or_acc
from plone.app.event.base import RET_MODE_BRAINS
from plone.app.event.dx.behaviors import EventAccessor
from plone.app.event.recurrence import EventOccurrenceAccessor
from plone.app.querystring import queryparser
from plone.base.interfaces import IImageScalesAdapter
from plone.event.interfaces import IEvent
from plone.event.interfaces import IEventAccessor
from plone.event.interfaces import IEventRecurrence
from plone.event.interfaces import IRecurrenceSupport
from plone.restapi.deserializer import json_body
from plone.restapi.services import Service
from Products.CMFPlone.interfaces import IPloneSiteRoot
from Products.CMFPlone.utils import safe_hasattr
from zope.component import getMultiAdapter
from zope.component import queryMultiAdapter

zcatalog_version = get_distribution("Products.ZCatalog").version
if parse_version(zcatalog_version) >= parse_version("5.1"):
    SUPPORT_NOT_UUID_QUERIES = True
else:
    SUPPORT_NOT_UUID_QUERIES = False


def _to_pydate(value):
    """Normalize a Zope DateTime or a Python datetime to a Python date."""
    if hasattr(value, "asdatetime"):
        value = value.asdatetime()
    return value.date()


def _event_start_matches_own_rule(accessor):
    """Whether an event's own start date is actually a valid occurrence of
    its recurrence rule.

    plone.event.recurrence.recurrence_sequence_ical always force-includes
    the event's start date in the recurrence set (RFC5545 DTSTART
    semantics), even when it doesn't satisfy the RRULE itself, e.g. a
    FREQ=WEEKLY;BYDAY=MO,FR rule starting on a Thursday. We don't want that
    date to show up in the @scadenziario listing, so we recompute the rule
    on its own, without that forced inclusion, to check it.
    """
    recrule = getattr(accessor, "recurrence", None)
    event_start = getattr(accessor, "start", None)
    if not recrule or not event_start:
        return True
    # dateutil refuses a tz-aware dtstart together with a tz-naive UNTIL
    # (as recurrence_sequence_ical produces one): mirror that function's
    # own workaround of stripping the tzinfo before parsing the rule.
    naive_start = event_start.replace(tzinfo=None)
    try:
        rset = rrule.rrulestr(
            recrule, dtstart=naive_start, forceset=True, ignoretz=True
        )
    except (ValueError, TypeError):
        return True
    return next(iter(rset), None) == naive_start


class BaseService(Service):
    def expand_events(
        self, events, ret_mode, start=None, end=None, sort=None, sort_reverse=None
    ):
        """Expand to the recurrence occurrences of a given set of events.

        :param events: IEvent based objects or IEventAccessor object wrapper.

        :param ret_mode: Return type of search results. These options are
                        available:

                            * 2 (objects): Return results as IEvent and/or
                                            IOccurrence objects.
                            * 3 (accessors): Return results as IEventAccessor
                                            wrapper objects.
                        Option "1" (brains) is not supported.

        :type ret_mode: integer [2|3]

        :param start: Date, from which on events should be expanded.
        :type start: Python datetime.

        :param end: Date, until which events should be expanded.
        :type end: Python datetime

        :param sort: Object or IEventAccessor Attribute to sort on.
        :type sort: string

        :param sort_reverse: Change the order of the sorting.
        :type sort_reverse: boolean

        COPIATO DA plone.app.event 3.2.10 perché nella 3.2.13 è cambiato e si
        rompe con i parametri che gli passiamo. Visto che la logica ci andava
        bene così, non stiamo a metterci mano.

        """

        assert ret_mode is not RET_MODE_BRAINS  # nosec

        exp_result = []
        for it in events:
            obj = it.getObject() if getattr(it, "getObject", False) else it
            if IEventRecurrence.providedBy(obj):
                occurrences = [
                    _obj_or_acc(occ, ret_mode)
                    for occ in IRecurrenceSupport(obj).occurrences(start, end)
                ]
                accessor = IEventAccessor(obj)
                if (
                    occurrences
                    and occurrences[0].start == accessor.start
                    and not _event_start_matches_own_rule(accessor)
                ):
                    occurrences = occurrences[1:]
            elif IEvent.providedBy(obj):
                occurrences = [_obj_or_acc(obj, ret_mode)]
            else:
                # No IEvent based object. Could come from a collection.
                continue
            exp_result += occurrences
        if sort:
            exp_result.sort(key=lambda x: _get_compare_attr(x, sort))
        if sort_reverse:
            exp_result.reverse()
        return exp_result


class ScadenziarioSearchPost(BaseService):
    """
    Ritorna la lista dei giorni in cui sono presenti elementi da visualizzare
    {
        "@id": "http://localhost:9080/Plone/@scadenziario",
        "items": [
            "2020/11/19",
            "2020/11/26",
            "2020/12/17",
            "2020/12/24",
            "2020/12/31",
            "2021/01/07"
        ]
    }
    """

    @staticmethod
    def _normalize_query(query):
        """Converte in DateTime i valori stringa (es. "2026-11-12") degli
        operatori largerThan/lessThan sulle date. Gli indici
        DateRecurringIndex (effectivestart/effectiveend) non sanno convertire
        le stringhe e il catalogo va in errore (500).
        """
        normalized = []
        for row in query:
            row = dict(row)
            operation = row.get("o", "")
            value = row.get("v")
            if (
                ".operation.date." in operation
                and operation.endswith(("largerThan", "lessThan"))
                and isinstance(value, str)
                and value
            ):
                try:
                    row["v"] = DateTime(value)
                except Exception:  # nosec
                    pass
            normalized.append(row)
        return normalized

    @staticmethod
    def _get_range(query_for_catalog):
        """Ricava (start, end) da usare per espandere le ricorrenze.

        Gli indici "start"/"end" possono arrivare dal parser come:
        - lista [da, a] con range "minmax" (es. "nei prossimi N giorni"),
        - singola data con range "min" o "max".
        Va sempre estratta una singola data (o None) per start ed end,
        altrimenti plone.event ignora il limite e restituisce tutte le
        occorrenze.
        """
        start = None
        end = None
        start_crit = query_for_catalog.get("start") or query_for_catalog.get(
            "effectivestart"
        )
        if start_crit:
            value = start_crit.get("query")
            range_ = start_crit.get("range", "")
            if isinstance(value, (list, tuple)):
                dates = [v for v in value if v]
                if dates:
                    start = min(dates)
                    if range_ == "minmax" and len(dates) > 1:
                        end = max(dates)
            elif value:
                if range_ == "max":
                    end = value
                else:
                    start = value
        end_crit = query_for_catalog.get("end") or query_for_catalog.get("effectiveend")
        if end_crit and end is None:
            value = end_crit.get("query")
            range_ = end_crit.get("range", "")
            # con "min" (es. "con fine evento da domani") non impostiamo
            # un end: la generazione delle ricorrenze scarterebbe tutte
            # quelle con inizio nel futuro (until < data della ricorrenza).
            if range_ != "min" and value:
                if isinstance(value, (list, tuple)):
                    value = max(v for v in value if v)
                end = value
        return start, end

    @staticmethod
    def _filter_by_range(occurrences, start, end):
        """Scarta le occorrenze che non si sovrappongono a [start, end]."""
        if start is None and end is None:
            return occurrences
        start = DateTime(start) if start is not None else None
        end = DateTime(end) if end is not None else None
        result = []
        for occ in occurrences:
            occ_start = DateTime(occ.start)
            occ_end = DateTime(occ.end) if occ.end else occ_start
            if end is not None and occ_start > end:
                continue
            if start is not None and occ_end < start:
                continue
            result.append(occ)
        return result

    def reply(self):
        data = json_body(self.request)
        query = data.get("query", None)
        # b_start = int(data.get("b_start", 0))
        # b_size = int(data.get("b_size", 25))
        sort_on = data.get("sort_on", None)
        sort_order = data.get("sort_order", None)
        limit = int(data.get("limit", 1000))
        # fullobjects = data.get("fullobjects", False)

        if query is None:
            raise Exception("No query supplied")
        query = self._normalize_query(query)

        if sort_order:
            sort_order = "descending" if sort_order == "descending" else "ascending"

        querybuilder = getMultiAdapter(
            (self.context, self.request), name="querybuilderresults"
        )
        querybuilder_parameters = dict(
            query=query,
            brains=True,
            # b_start=b_start,
            # b_size=b_size,
            sort_on=sort_on,
            sort_order=sort_order,
            limit=limit,
        )

        # Exclude "self" content item from the results when ZCatalog supports
        # NOT UUID
        # queries and it is called on a content object.
        if not IPloneSiteRoot.providedBy(self.context) and SUPPORT_NOT_UUID_QUERIES:
            querybuilder_parameters.update(
                dict(custom_query={"UID": {"not": self.context.UID()}})
            )

        # Ottieni tutti i risultati
        results = querybuilder(**querybuilder_parameters)

        # preparati per l'expand degli eventi.
        not_events = [x for x in results if x.portal_type != "Event"]
        events = [x for x in results if x.portal_type == "Event"]
        # prende la query e la trasforma in una query per il catalogo
        # così poi se e quando dobbiamo litigare con delle ricorrenze e date
        # di start ed end, le abbiamo già calcolate, come plone le proporrebbe
        # al catalogo
        query_for_catalog = queryparser.parseFormquery(
            self.context, query, sort_on=sort_on, sort_order=sort_order
        )
        start, end = self._get_range(query_for_catalog)
        expanded_events = self.expand_events(events, 3, start, end)
        expanded_events = self._filter_by_range(expanded_events, start, end)
        all_results = not_events + expanded_events
        brains_grouped = {}
        for brain in all_results:
            if not safe_hasattr(brain, "start") or not brain.start:
                continue
            # brain.start/brain.end sono già quelli della singola occorrenza
            # (calcolati da expand_events/IRecurrenceSupport quando è
            # impostata una recurrence, altrimenti quelli dell'evento
            # stesso): la ricorrenza ha quindi già la precedenza sull'intero
            # intervallo start-end dell'evento master.
            start_day = _to_pydate(brain.start)
            end_day = start_day
            if safe_hasattr(brain, "end") and brain.end:
                candidate_end_day = _to_pydate(brain.end)
                if candidate_end_day > start_day:
                    end_day = candidate_end_day
            day = start_day
            while day <= end_day:
                brains_grouped.setdefault(day.strftime("%Y/%m/%d"), []).append(brain)
                day += timedelta(days=1)
        keys = list(brains_grouped.keys())
        if sort_order == "descending":
            keys.sort(reverse=True)
        else:
            keys.sort()

        return {"@id": self.request.get("URL"), "items": keys}


class ScadenziarioDayPost(BaseService):
    def _get_extra_event_data(self, event_obj):
        """Hook for subclasses to contribute extra fields to an event's
        result item.

        :param event_obj: the underlying Event object for the result item
            (already resolved from brain.context, or from its parent for an
            Occurrence).
        :returns: a dict merged into the item returned to the client.
        """
        return {}

    def reply(self):
        data = json_body(self.request)
        query = data.get("query", None)
        sort_on = data.get("sort_on", None)
        sort_order = data.get("sort_order", None)

        if query is None:
            raise Exception("No query supplied")

        if sort_order not in {"descending", "ascending"}:
            sort_order = "ascending"

        # results = querybuilder(**querybuilder_parameters)
        # Seems that origina querybuilder is not able to handle event search on
        # a single day... I can handle this calling catalog and going through
        # DateTime conversion
        query_for_catalog = queryparser.parseFormquery(
            self.context, query, sort_on=sort_on, sort_order=sort_order
        )
        query_for_catalog["start"]["query"][0] = DateTime(
            query_for_catalog["start"]["query"][0]
        )
        query_for_catalog["start"]["query"][1] = DateTime(
            query_for_catalog["start"]["query"][1]
        )
        day_start = query_for_catalog["start"]["query"][0]
        day_end = query_for_catalog["start"]["query"][1]
        day_key = day_start.strftime("%Y/%m/%d")

        results = self.context.portal_catalog(query_for_catalog)
        # preparati per l'expand degli eventi.
        not_events = [x for x in results if x.portal_type != "Event"]

        # Per gli eventi non basta cercare chi ha "start" nel giorno
        # richiesto: un evento che dura più giorni deve comparire in ognuno
        # di essi. Cerchiamo quindi tutti gli eventi che si sovrappongono al
        # giorno richiesto (inizio entro la fine giornata e fine dopo
        # l'inizio giornata), come fa plone.app.event.base.start_end_query.
        events_query = dict(query_for_catalog)
        events_query["start"] = {"query": day_end, "range": "max"}
        events_query["end"] = {"query": day_start, "range": "min"}
        events = [
            x
            for x in self.context.portal_catalog(events_query)
            if x.portal_type == "Event"
        ]

        expanded_events = self.expand_events(
            events, 3, day_start.asdatetime(), day_end.asdatetime()
        )
        correct_events = []
        for x in expanded_events:
            # x.start/x.end sono quelli della singola occorrenza (la
            # ricorrenza ha precedenza sull'intervallo start-end dell'evento
            # master, si veda self.expand_events). Confrontiamo usando Zope
            # DateTime, che gestisce senza errori sia datetime naive che
            # aware (a differenza di un confronto diretto fra oggetti
            # datetime Python con tzinfo differenti).
            occ_start = DateTime(x.start)
            occ_end = DateTime(x.end) if x.end else occ_start
            if occ_start <= day_end and occ_end >= day_start:
                correct_events.append(x)

        all_results = not_events + correct_events

        brains_grouped = {day_key: []}
        for brain in all_results:
            if not safe_hasattr(brain, "start") or not brain.start:
                continue
            brains_grouped[day_key].append(brain)

        keys = list(brains_grouped.keys())
        keys.sort()

        results_to_be_returned = {}
        for key in keys:
            results_to_be_returned[key] = []
            for brain in brains_grouped[key]:
                if isinstance(brain, (EventAccessor, EventOccurrenceAccessor)):
                    if brain.context.portal_type == "Occurrence":
                        event_obj = brain.context.aq_parent
                        url = brain.url[:-10]
                    else:
                        event_obj = brain.context
                        url = brain.url
                    scales = queryMultiAdapter(
                        (event_obj, self.request), IImageScalesAdapter
                    )
                    image_scales = scales()

                    image_field_name = None
                    if getattr(event_obj, "preview_image", None):
                        image_field_name = "preview_image"
                    elif getattr(event_obj, "image", None):
                        image_field_name = "image"

                    item = {
                        "@id": url,
                        "id": brain.id,
                        "title": brain.title,
                        "text": brain.description,
                        "start": brain.start.isoformat(),
                        "type": self.context.translate("Event"),
                        "category": brain.subjects,
                        "image_scales": image_scales,
                        "image": (
                            image_scales.get(image_field_name)
                            if image_field_name
                            else None
                        ),
                        "image_field": image_field_name,
                    }
                    item.update(self._get_extra_event_data(event_obj))
                    results_to_be_returned[key].append(item)

                else:
                    results_to_be_returned[key].append(
                        {
                            "@id": brain.getURL(),
                            "id": brain.getId,
                            "title": brain.Title,
                            "text": brain.Description,
                            "start": brain.start.isoformat(),
                            "type": self.context.translate(brain.portal_type),
                            "category": brain.subject,
                        }
                    )

        return {
            "@id": self.request.get("URL"),
            "items": results_to_be_returned,
        }
