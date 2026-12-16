from pydantic import BaseModel, Field


class TwoFactorSetup(BaseModel):
    secret: str  # to type into the app if the QR code can't be scanned
    otpauth_uri: str
    qr_svg: str
    setup_token: str  # send back with the first code to turn it on (10 minutes)


class TwoFactorEnable(BaseModel):
    setup_token: str = Field(..., max_length=2000)
    code: str = Field(..., max_length=32)
    password: str = Field(..., max_length=200)


class TwoFactorConfirm(BaseModel):
    """Your password and a current code (or a recovery code)."""
    password: str = Field(..., max_length=200)
    code: str = Field(..., max_length=32)


class RecoveryCodes(BaseModel):
    recovery_codes: list[str]  # each works once instead of a code; shown only now
