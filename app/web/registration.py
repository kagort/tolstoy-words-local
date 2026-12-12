"""Account requests and administrator review."""

import hashlib
import os
import re
import secrets

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.services import accounts
from app.web.deps import flash, is_admin, render

router = APIRouter()


def documents():
    operator = os.getenv("PRIVACY_OPERATOR", "").strip()
    contact = os.getenv("PRIVACY_CONTACT", "").strip()
    draft = not operator or not contact
    identity = f"Оператор — {operator or 'не указан'}. Контакт для обращений и отзыва согласия — {contact or 'не указан'}."
    retention = ("Анкета удаляется из рабочей базы при принятии решения. Через 30 дней нерассмотренная заявка "
                 "истекает и удаляется фоновым обработчиком. При отказе удаляется вся заявка. После одобрения "
                 "логин, хеш пароля, дата заявки и запись о согласии хранятся до удаления аккаунта.")
    policy = [
        identity,
        "Эта политика касается регистрации и доступа к личному кабинету Quotverba. Основание обработки — согласие заявителя.",
        "Администратор использует ФИО и электронную почту для рассмотрения заявки и связи с заявителем. "
        "Организация и научные интересы помогают оценить исследовательскую задачу. Их можно не указывать.",
        "Для входа нужен логин и пароль. Выберите псевдоним. Сервер хранит хеш пароля с индивидуальной солью. "
        "Для поддержания сеанса браузер получает подписанный файл cookie с идентификатором сессии или аккаунта и логином.",
        retention,
        "Анкета доступна в интерфейсе только администратору. Штатные резервные копии исключают поля анкеты, "
        "но могут содержать данные учётной записи и запись о согласии до ротации копий. "
        "Материалы личного кабинета имеют отдельный срок хранения 72 часа.",
        "Для доступа к данным, исправления, блокирования, удаления или отзыва согласия обратитесь к оператору, "
        "указав логин. Не отправляйте пароль. После проверки обращения оператор прекращает обработку и уничтожает "
        "данные в установленные законом сроки, если нет другого законного основания для хранения. "
        "Действия оператора можно обжаловать в Роскомнадзоре или суде.",
    ]
    consent = [
        identity,
        "Я добровольно даю оператору согласие на обработку моих ФИО, электронной почты, указанных мной организации "
        "и области научных интересов для рассмотрения заявки и связи со мной по ней. Для создания аккаунта и входа "
        "разрешаю обрабатывать логин, пароль для вычисления хеша, хеш пароля, идентификатор аккаунта, дату заявки "
        "и запись о данном согласии.",
        "Разрешаю сбор, запись, систематизацию, хранение, уточнение, извлечение, использование, блокирование, "
        "удаление и уничтожение с использованием средств автоматизации и вручную. Согласие не распространяется "
        "на публикацию моих данных и рекламные рассылки.",
        retention,
        "Согласие действует для каждой цели до её достижения или до отзыва. Для отзыва я могу направить "
        "оператору обращение по указанному выше адресу, указав свой логин.",
    ]
    version = hashlib.sha256(repr((policy, consent)).encode()).hexdigest()[:16]
    return dict(policy=policy, consent=consent, version=version, draft=draft)


@router.get("/privacy")
@router.get("/consent")
def document(request: Request):
    return render(request, "privacy.html", is_consent=request.url.path == "/consent", **documents())


def token_for(request):
    return request.session.setdefault("registration_csrf", secrets.token_urlsafe(32))


def verify(request, token):
    if not secrets.compare_digest(token_for(request).encode(), token.encode()):
        raise HTTPException(403, "Обновите страницу и повторите действие")


@router.get("/register")
def form(request: Request):
    if request.session.get("user"):
        return RedirectResponse("/", 303)
    return render(request, "register.html", token=token_for(request), **documents())


@router.post("/register")
def register(request: Request, username: str = Form(""), password: str = Form(""),
             repeat: str = Form(""), token: str = Form(""), full_name: str = Form(""),
             email: str = Form(""), organization: str = Form(""), interests: str = Form(""),
             policy_read: str = Form(""), agreement: str = Form(""), version: str = Form("")):
    verify(request, token)
    if request.session.get("user"):
        raise HTTPException(403)
    docs = documents()
    details = dict(full_name=full_name.strip(), email=email.strip(), organization=organization.strip(),
                   interests=interests.strip())
    try:
        if version != docs["version"]:
            raise ValueError("Документы обновились. Ознакомьтесь с новой редакцией.")
        if policy_read != "yes" or agreement != "yes":
            raise ValueError("Ознакомьтесь с политикой и отдельно подтвердите согласие на обработку данных")
        if not details["full_name"] or any("\x00" in value or len(value) > limit
                                           for value, limit in zip(details.values(), (160, 254, 200, 500))):
            raise ValueError("Проверьте ФИО и длину полей анкеты")
        if not re.fullmatch(r"[^@\s<>]+@(?:[\w-]+\.)+[a-zA-Zа-яА-Я]{2,63}", details["email"]):
            raise ValueError("Укажите корректный адрес электронной почты")
        if password != repeat:
            raise ValueError("Пароли не совпадают")
        accounts.create(username, password, application=details, consent={**docs, "policy_read": True, "agreed": True})
    except ValueError as exc:
        return render(request, "register.html", token=token_for(request), error=str(exc), username=username,
                      **docs, **details)
    flash(request, "Заявка отправлена. После одобрения администратором войдите с выбранным логином и паролем.", "success")
    return RedirectResponse("/" if request.session.get("guest_id") else "/login", 303)


@router.get("/admin/registrations")
def requests_page(request: Request):
    if not is_admin(request):
        raise HTTPException(403)
    return render(request, "registrations.html", applications=accounts.requests_pending(), token=token_for(request))


@router.post("/admin/registrations/{account_id}")
def review(request: Request, account_id: str, decision: str = Form(...), token: str = Form("")):
    if not is_admin(request):
        raise HTTPException(403)
    verify(request, token)
    if decision not in ("approve", "reject"):
        raise HTTPException(400)
    approved = decision == "approve"
    if accounts.review(account_id, approved):
        flash(request, "Доступ открыт" if approved else "Заявка отклонена", "success")
    else:
        flash(request, "Заявка уже рассмотрена, истекла или требует повторной подачи")
    return RedirectResponse("/admin/registrations", 303)
