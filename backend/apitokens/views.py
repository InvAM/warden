"""Web API (session auth) to manage personal tokens and organization auth tokens."""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from orgs.models import Membership, Role
from warden.api import bad_request, get_membership, iso, no_content

from .models import DEFAULT_USER_SCOPES, ORG_TOKEN_SCOPES, USER_SCOPES, OrgAuthToken, UserApiToken
from .tokens import generate_org_token, generate_user_token, hash_token

MAX_TOKENS = 100


def _audit_user_token(request, action: str, token: UserApiToken) -> None:
    """Personal tokens act in every organization of their owner, so each of them records the change.

    Only the name, id and scopes are logged, never the token value.
    """
    data = {"scopes": list(token.scopes or [])}
    for membership in Membership.objects.filter(user=request.user).select_related("organization"):
        audit.log(request, membership.organization, action, target=("api_token", token.pk, token.name), data=data)


def _user_ref(user) -> dict | None:
    if user is None:
        return None
    return {"id": user.pk, "email": user.email, "name": user.display_name}


def user_token_dict(token: UserApiToken, raw: str | None = None) -> dict:
    data = {
        "id": token.pk,
        "name": token.name,
        "scopes": list(token.scopes or []),
        "tokenLastChars": token.token_last_chars,
        "createdAt": iso(token.created_at),
        "lastUsedAt": iso(token.last_used_at),
        "expiresAt": iso(token.expires_at),
    }
    if raw is not None:
        data["token"] = raw
    return data


def org_token_dict(token: OrgAuthToken, raw: str | None = None) -> dict:
    data = {
        "id": token.pk,
        "name": token.name,
        "scopes": list(token.scopes or []),
        "tokenLastChars": token.token_last_chars,
        "createdAt": iso(token.created_at),
        "lastUsedAt": iso(token.last_used_at),
        "createdBy": _user_ref(token.created_by),
    }
    if raw is not None:
        data["token"] = raw
    return data


class UserTokenSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, trim_whitespace=True)
    scopes = serializers.ListField(
        child=serializers.ChoiceField(choices=USER_SCOPES), allow_empty=False, default=DEFAULT_USER_SCOPES
    )
    expiresInDays = serializers.IntegerField(min_value=1, max_value=3650, required=False, allow_null=True)  # noqa: N815


class OrgTokenSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, trim_whitespace=True)


class UserTokenListView(APIView):
    def get(self, request):
        tokens = UserApiToken.objects.filter(user=request.user)
        return Response({"tokens": [user_token_dict(t) for t in tokens], "availableScopes": USER_SCOPES})

    def post(self, request):
        serializer = UserTokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if UserApiToken.objects.filter(user=request.user).count() >= MAX_TOKENS:
            raise bad_request(f"Puedes tener como máximo {MAX_TOKENS} tokens personales.")
        raw = generate_user_token()
        days = data.get("expiresInDays")
        token = UserApiToken.objects.create(
            user=request.user,
            name=data["name"],
            scopes=sorted(set(data["scopes"]), key=USER_SCOPES.index),
            token_hash=hash_token(raw),
            token_last_chars=raw[-4:],
            expires_at=timezone.now() + timedelta(days=days) if days else None,
        )
        _audit_user_token(request, "api_token.create", token)
        return Response(user_token_dict(token, raw), status=status.HTTP_201_CREATED)


class UserTokenDetailView(APIView):
    def delete(self, request, token_id):
        token = UserApiToken.objects.filter(user=request.user, pk=token_id).first()
        if token is None:
            raise NotFound("Token no encontrado.")
        _audit_user_token(request, "api_token.revoke", token)
        token.delete()
        return no_content()


class OrgTokenListView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        tokens = OrgAuthToken.objects.filter(organization=membership.organization).select_related("created_by")
        return Response([org_token_dict(t) for t in tokens])

    def post(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = OrgTokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        organization = membership.organization
        raw = generate_org_token(organization.slug)
        with transaction.atomic():
            token = OrgAuthToken.objects.create(
                organization=organization,
                name=serializer.validated_data["name"],
                scopes=list(ORG_TOKEN_SCOPES),
                token_hash=hash_token(raw),
                token_last_chars=raw[-4:],
                created_by=request.user,
            )
            audit.log(request, organization, "auth_token.create", target=("auth_token", token.pk, token.name))
        return Response(org_token_dict(token, raw), status=status.HTTP_201_CREATED)


class OrgTokenDetailView(APIView):
    def delete(self, request, org, token_id):
        membership = get_membership(request, org, Role.ADMIN)
        token = OrgAuthToken.objects.filter(organization=membership.organization, pk=token_id).first()
        if token is None:
            raise NotFound("Token no encontrado.")
        with transaction.atomic():
            target = ("auth_token", token.pk, token.name)
            audit.log(request, membership.organization, "auth_token.revoke", target=target)
            token.delete()
        return no_content()
