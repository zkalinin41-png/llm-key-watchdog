"""IAM calls used by the Bedrock kill switch.

Deactivate: ``iam.UpdateAccessKey`` with ``Status=Inactive``. Undo is the same
call with ``Status=Active``. IAM documents that you can switch a key back.
https://docs.aws.amazon.com/IAM/latest/UserGuide/id-credentials-access-keys-update.html

Deny: ``iam.PutUserPolicy`` with the inference actions from the Bedrock
identity-policy examples. Undo is ``iam.DeleteUserPolicy``.
https://docs.aws.amazon.com/bedrock/latest/userguide/security_iam_id-based-policy-examples.html

The same page says ``Converse`` and ``StartAsyncInvoke`` are authorized as
``bedrock:InvokeModel``, and ``ConverseStream`` as
``bedrock:InvokeModelWithResponseStream``. ``Resource`` is ``*`` so the deny
covers foundation models and inference profiles, which is broader than the
single-model example in the docs.

IAM authorization is eventually consistent. A change can take seconds or longer
to apply.
https://docs.aws.amazon.com/IAM/latest/UserGuide/troubleshoot_general.html
"""

from __future__ import annotations

import json
from typing import Any

POLICY_NAME = "llm-key-watchdog-deny-bedrock"

DENY_POLICY: dict[str, Any] = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "LlmKeyWatchdogDenyBedrockInference",
            "Effect": "Deny",
            "Action": [
                "bedrock:InvokeModel",
                "bedrock:InvokeModelWithResponseStream",
                "bedrock:CreateModelInvocationJob",
            ],
            "Resource": "*",
        }
    ],
}


def deactivate_call(user: str, access_key_id: str) -> str:
    return f"iam.UpdateAccessKey UserName={user} AccessKeyId={access_key_id} Status=Inactive"


def deactivate_undo(user: str, access_key_id: str) -> str:
    return f"aws iam update-access-key --user-name {user} --access-key-id {access_key_id} --status Active"


def deny_call(user: str) -> str:
    return f"iam.PutUserPolicy UserName={user} PolicyName={POLICY_NAME}"


def deny_undo(user: str) -> str:
    return f"aws iam delete-user-policy --user-name {user} --policy-name {POLICY_NAME}"


def deactivate(client: Any, user: str, access_key_id: str) -> None:
    client.update_access_key(UserName=user, AccessKeyId=access_key_id, Status="Inactive")


def put_deny(client: Any, user: str) -> None:
    client.put_user_policy(
        UserName=user,
        PolicyName=POLICY_NAME,
        PolicyDocument=json.dumps(DENY_POLICY),
    )
