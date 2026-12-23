#pragma once
#include "IdentityProtocol.h"

namespace Identity {
// Wire and NVS format: operation(4), canonical UUID(36), base64url key(43),
// SHA-256(32). The checksum detects damage; it provides NO secrecy or authority.
constexpr char prototypeNamespace[] = "wb_proto_v1";
constexpr char prototypeKey[] = "identity";
constexpr size_t recordPayload = 83;
struct PrototypeRecord {
  uint8_t bytes[recordPayload + 32] = {};
  ~PrototypeRecord() {
    volatile uint8_t *p = bytes;
    for (size_t i = 0; i < sizeof(bytes); ++i) p[i] = 0;
  }
  bool revoked() const { return memcmp(bytes, "WBR1", 4) == 0; }
  bool matches(const char *id) const {
    return id && uuid(id) && memcmp(bytes + 4, id, 36) == 0;
  }
  template<class Hash>
  bool valid(Hash hash) const {
    uint8_t sum[32];
    if (!hash(bytes, recordPayload, sum) || memcmp(sum, bytes + recordPayload, 32)) return false;
    char id[37] = {};
    memcpy(id, bytes + 4, 36);
    if (!uuid(id)) return false;
    if (revoked()) {
      for (size_t i = 40; i < recordPayload; ++i) if (bytes[i]) return false;
      return true;
    }
    if (memcmp(bytes, "WBP1", 4)) return false;
    for (size_t i = 40; i < recordPayload; ++i) {
      if (!bytes[i] || !strchr("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_", bytes[i]))
        return false;
    }
    // 32 bytes encoded without padding leave two unused bits.
    return strchr("AEIMQUYcgkosw048", bytes[82]) != nullptr;
  }
};

template<class Store, class Hash>
bool readPrototype(Store &store, Hash hash, const char *expected, char (&secret)[44]) {
  memset(secret, 0, sizeof(secret));
  PrototypeRecord record;
  if (!store.read(record) || !record.valid(hash) || record.revoked() || !record.matches(expected))
    return false;
  memcpy(secret, record.bytes + 40, 43);
  return true;
}

template<class Store, class Hash>
bool savePrototype(Store &store, Hash hash, const PrototypeRecord &incoming) {
  if (!incoming.valid(hash)) return false;
  PrototypeRecord old;
  if (store.exists()) {
    if (!store.read(old) || !old.valid(hash)) return false;
    // Change board IDs only after a local tombstone. A wrong-ID revoke never wins.
    if ((!old.revoked() || incoming.revoked()) && memcmp(old.bytes + 4, incoming.bytes + 4, 36))
      return false;
  } else if (incoming.revoked()) return false;
  PrototypeRecord verify;
  return store.write(incoming) && store.read(verify) && verify.valid(hash) &&
         !memcmp(verify.bytes, incoming.bytes, sizeof(verify.bytes));
}
}  // namespace Identity
