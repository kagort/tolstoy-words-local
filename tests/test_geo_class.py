"""Правка класса из географии без внешней базы и запуска распознавания."""

from types import SimpleNamespace
from unittest.mock import Mock

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Entity, EntityAlias, EntityOverride, Place
from app.services import entities, geo, matching
from app.web.deps import templates
from app.web.pages import entities_etype


def test_geo_class_form_for_both_tables():
    request = SimpleNamespace(url=SimpleNamespace(path="/analysis", query="tab=geo&corpus_id=1"))
    places = {"points": [{"name": "Ростов", "options": []}],
              "unresolved": [{"name": "Город N", "options": []}]}
    html = templates.get_template("_geo.html").render(
        request=request, tab="geo", geo=places, geo_mode="places", sel=SimpleNamespace(query=lambda _: ""),
        qs=lambda *args, **kwargs: "", icon=lambda _: "", term=lambda _: "",
        PLACE_MODES={}, EDIT_KINDS={}, GEO_KINDS={},
    )
    forms = html.split('action="/entities/etype"')[1:]
    assert len(forms) == 2
    for part, name in zip(forms, ("Ростов", "Город N")):
        form = part.split("</form>")[0]
        assert f'name="names" value="{name}"' in form
        assert 'name="back" value="/analysis?tab=geo&amp;corpus_id=1"' in form
        assert all(f'option value="{code}"' in form for code in ("LOC", "PER", "ORG", "hide"))


def test_geo_class_and_hide(monkeypatch):
    engine = create_engine("sqlite://")
    for model in (Entity, EntityAlias, EntityOverride, Place):
        model.__table__.create(engine)
    monkeypatch.setattr(entities, "texts_without_entities", lambda *_: [])
    recalc = Mock()
    monkeypatch.setattr(matching, "flag_name_hits", recalc)
    back = "/analysis?tab=geo&corpus_id=1"
    request = SimpleNamespace(session={})

    with Session(engine) as db:
        for tid in (1, 2):
            db.add(Entity(id=tid, text_id=tid, sentence_id=tid, etype="LOC", norm="Ростов",
                          surface="Ростов", start_char=0, end_char=6))
        db.add(Place(norm=geo.key("Ростов"), source="manual", lat=57.18, lon=39.42))
        db.commit()
        assert geo.place_map(db, [1])["n_mentions"] == 1

        def apply_class(value):
            response = entities_etype(request, names=["Ростов"], names_all="", etype=value, back=back, db=db)
            assert response.status_code == 303 and response.headers["location"] == back

        for value in ("PER", "ORG"):
            apply_class(value)
            assert sorted(recalc.call_args.kwargs["text_ids"]) == [1, 2]
            assert geo.place_map(db, [1, 2])["total"] == 0
            item, = entities.entity_index(db, [1, 2])["items"]
            assert (item["etype"], item["count"]) == (value, 2)
            apply_class("LOC")
            assert geo.place_map(db, [1])["points"][0]["lat"] == 57.18

        apply_class("hide")
        assert geo.place_map(db, [1])["total"] == 0
        assert entities.entity_index(db, [1], hidden_only=True)["items"][0]["name"] == "Ростов"
        entities.set_hidden(db, ["Ростов"], False)
        db.flush()
        assert geo.place_map(db, [1])["n_mentions"] == 1
