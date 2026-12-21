#pragma once
// Public trust only. Rotate the leaf pin and validity window together at renewal.
namespace Identity {
constexpr char ca[] = R"PEM(-----BEGIN CERTIFICATE-----
MIIEQjCCAqqgAwIBAgIUUdxRkl+2O6WMAjyUTRxJXl7DCbYwDQYJKoZIhvcNAQEL
BQAwJzElMCMGA1UEAwwcV2hpdGVib2FyZCBSZXRyb2ZpdCBMb2NhbCBDQTAeFw0y
NjEyMjExMTM2MTNaFw0zMTEyMjAxMTQxMTNaMCcxJTAjBgNVBAMMHFdoaXRlYm9h
cmQgUmV0cm9maXQgTG9jYWwgQ0EwggGiMA0GCSqGSIb3DQEBAQUAA4IBjwAwggGK
AoIBgQCoxMqxebXL6oYuJEFcUvYveL7lG8Jyafoa+S9MJsDQ7dmoJU7sAPLw5G8M
0CXJNnXiQVwKUz34Rm2NQki0A6K+7nep18bSWNzGUfmsylJA3yrnmNnpklcikPFV
Tw0tN3v521vKfEvH39FpvD/9cv8TgQupUKJHXx5ssp45E2SFIpD/STV02CgwtEjG
ZdXeUVSCFkp5Pvc9U0HBDWiqZQIee6bLFwT1niJNl3uGptGwXIBraZWw64efYIBO
/xeP9ubY2LPr8qXNcdnp2ZBOrPwyf3vIBATlGG0LfW0+5+ShaaXBy4UU+wrqP3na
1LKs9DoMTN/zbyT4n/gil+gXqpumHPrG49Z2RX6V+WlDOjfiG+6E9W4ACGJk1wS/
/t945nOPx/U5pfBnsXcfB6qLSxC7mvv8Il0yrLa0F11gbYl+rGBaDcVDbP7pbGSP
gkUeRct2fsWoiI0qNwThvEK7ooOSIauGizg7fvTiI1dzA5rO9fGx5n5qgoE3r2hG
xGZtMDMCAwEAAaNmMGQwEgYDVR0TAQH/BAgwBgEB/wIBADAOBgNVHQ8BAf8EBAMC
AYYwHQYDVR0OBBYEFAl8tPH/HepSuhLyMmtlaLbhetF4MB8GA1UdIwQYMBaAFAl8
tPH/HepSuhLyMmtlaLbhetF4MA0GCSqGSIb3DQEBCwUAA4IBgQAl0K2tlv5Sosfl
Nb503J8US0g2oH3AO8UGZgCJnBJ6veqbYBQwUhdLEP7u1e7cZ2GVcKt4T/RSSkJ8
xOcxHO41T8O0RqTEscmwlR2uhKAwPx7QRJveUawVOU39jenBTwg1eOI5RHXbO88z
5PivZPsywwooHGQVgP10YiSrPWwpD98bOGxLrVKW673GoGYE5a/2G8PvGPa7GOf0
bnuLAsnUslABeipjgsvaGzFRMcJz7L44VFPusejKsZJNo8v05BlvSLhPIl5XBD2a
X3/PfGhSs29aND/Ski4hEDFwABaYRjdgY3At0VlInB//o9fnMXksFLqNN9kVOkvN
h21KpPd5CysULlLJxPayfYGeg1tDXTB3bT2uF+GSaKMVU/6ehr+8+gqoSYIU22Bw
JSv35EY9Y5Xat1Uf1j/ppqJDuGM083IbqiI2z6N7RwxjodP9hSS/jP3ifmPx2t3I
IO16jND4Xy77+KXLy3yEXB6Y8Dgu/h1mT4tov+Bz636rp8HlO44=
-----END CERTIFICATE-----
)PEM";
constexpr uint8_t leafHash[32] = {
  0x17, 0xc2, 0x5f, 0x4c, 0x43, 0x77, 0x09, 0x17, 0x20, 0xcf, 0x98, 0x9e, 0xc7, 0x37, 0xc7, 0x4d, 0x0e, 0xe0, 0x6c, 0x19, 0x72, 0x76, 0x66, 0x0c, 0x50, 0x9d, 0xdb, 0xc4, 0x9b, 0xd1, 0xd7, 0xa1
};
// Intersection of the verified project CA and pinned server validity (UTC).
constexpr int64_t validFrom = 1797852973;
constexpr int64_t validUntil = 1829389273;
}
