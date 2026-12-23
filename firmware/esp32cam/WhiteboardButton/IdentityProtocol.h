#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#ifndef _WIN32
#include <strings.h>
#endif
#include <time.h>
#include "IdentityTrust.h"

// Portable, bounded wire validation. No Arduino, Wi-Fi, or device state needed.
namespace Identity {
// Keep the permitted HTTPS authority, IP SAN and clock source on the same link.
constexpr char host[] = "192.168.137.1";
constexpr char hostHeader[] = "Host: 192.168.137.1:8443\r\n";
constexpr uint8_t hotspotIp[] = {192, 168, 137, 1};
constexpr uint32_t maxSyncAgeSeconds = 7200;
inline bool resetClock(bool started, bool local, bool changed) {
  return started && (!local || changed);
}
inline bool freshSync(uint32_t now, uint32_t last) {
  return last && now >= last && now - last < maxSyncAgeSeconds;
}
constexpr uint32_t exchangeMs = 12000;
constexpr uint32_t displayMs = 45000;
struct Request {
  char board[37];
  char challenge[44];
  uint32_t generation, started;
  uint16_t correlation;
};
struct Result {
  char receipt[44];
  char digits[7];
};

inline bool fresh(uint32_t now, uint32_t started, uint32_t limit,
                  uint32_t generation, uint32_t current) {
  return generation && generation == current && uint32_t(now - started) < limit;
}

inline bool token(const char *s) {
  if (strlen(s) != 43) return false;
  for (; *s; ++s)
    if (!strchr("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_", *s)) return false;
  return true;
}

inline bool uuid(const char *s) {
  if (strlen(s) != 36 || s[14] != '4' || !strchr("89ab", s[19])) return false;
  for (int i = 0; i < 36; ++i) {
    bool dash = i == 8 || i == 13 || i == 18 || i == 23;
    if (dash ? s[i] != '-' : !strchr("0123456789abcdef", s[i])) return false;
  }
  return true;
}

// These two tiny protocol objects contain only unescaped ASCII string pairs.
// Accept either key order and JSON whitespace, but never duplicate/extra fields.
struct Field { const char *name; char *out; size_t size; };
inline bool fields(const char *s, size_t n, Field *expected, size_t count) {
  const char *end = s + n;
  if (memchr(s, 0, n)) return false;
  auto space = [&]() { while (s < end && strchr(" \t\r\n", *s)) ++s; };
  auto take = [&](char c) { space(); return s < end && *s++ == c; };
  if (!take('{')) return false;
  for (size_t i = 0; i < count; ++i) {
    if ((i && !take(',')) || !take('"')) return false;
    Field *match = nullptr;
    for (size_t j = 0; j < count; ++j) {
      Field &f = expected[j];
      if (!f.name) continue;
      size_t len = strlen(f.name);
      if (size_t(end - s) > len && s[len] == '"' && !memcmp(s, f.name, len)) {
        match = &f;
        f.name = nullptr;
        s += len + 1;
        break;
      }
    }
    if (!match || !take(':') || !take('"') || size_t(end - s) <= match->size ||
        s[match->size] != '"') return false;
    memcpy(match->out, s, match->size);
    match->out[match->size] = 0;
    s += match->size + 1;
  }
  if (!take('}')) return false;
  space();
  return s == end;
}

inline bool parseRequest(const char *s, size_t n, Request &r) {
  char action[9];
  Field f[] = {{"action", action, 8}, {"board_id", r.board, 36}, {"challenge", r.challenge, 43}};
  return fields(s, n, f, 3) && !strcmp(action, "identify") && uuid(r.board) && token(r.challenge);
}

inline bool parseResult(const char *s, size_t n, Result &r) {
  Field f[] = {{"receipt", r.receipt, 43}, {"code", r.digits, 6}};
  return fields(s, n, f, 2) && token(r.receipt) && strspn(r.digits, "0123456789") == 6;
}

inline int notification(char *out, size_t n, uint16_t id, const Result &r) {
  return snprintf(out, n, "{\"v\":1,\"corr\":%u,\"kind\":\"identity\",\"receipt\":\"%s\"}",
                  unsigned(id), r.receipt);
}

inline bool inWindow(int64_t utc) {
  return utc >= validFrom && utc < validUntil;
}

// Cross-check the independently synchronized UTC clock with the authenticated
// listener's Date. Never initialize time from an unverified HTTP response.
inline bool consistentDate(const char *date, time_t utc) {
  if (!inWindow(utc) || strlen(date) != 29) return false;
  for (int delta = -10; delta <= 10; ++delta) {
    time_t candidate = utc + delta;
    if (!inWindow(candidate)) continue;
    struct tm t = {};
#ifdef _WIN32
    if (gmtime_s(&t, &candidate)) continue;
#else
    if (!gmtime_r(&candidate, &t)) continue;
#endif
    char stamp[32];
    if (strftime(stamp, sizeof(stamp), "%a, %d %b %Y %H:%M:%S GMT", &t) == 29 &&
        !strcmp(date, stamp)) return true;
  }
  return false;
}
inline int compareHeader(const char *a, const char *b) {
#ifdef _WIN32
  return _stricmp(a, b);
#else
  return strcasecmp(a, b);
#endif
}

// Only fixed-length JSON from the native ASGI listener. Never follow a redirect.
template<class Client, class Active, class Wait>
bool readJson(Client &c, Active active, Wait wait, time_t utc, char (&body)[193]) {
  char line[256], date[30] = {};
  size_t used = 0, length = 0, total = 0, offset = 0;
  bool status = false, json = false, headers = true;
  while (active()) {
    if (!c.available()) {
      if (!c.connected()) return false;
      wait();
      continue;
    }
    int v = c.read();
    if (v <= 0 || v > 127) return false;
    if (!headers) {
      body[offset++] = char(v);
      if (offset == length) {
        body[offset] = 0;
        return consistentDate(date, utc) && active();
      }
      continue;
    }
    if (++total > 2048 || used >= sizeof(line) - 1) return false;
    if (v != '\n') {
      line[used++] = char(v);
      continue;
    }
    if (!used || line[used - 1] != '\r') return false;
    line[used - 1] = 0;
    used = 0;
    if (!status) {
      if (strcmp(line, "HTTP/1.1 200 OK")) return false;
      status = true;
    } else if (!*line) {
      if (!length || !json || !date[0]) return false;
      headers = false;
    } else {
      char *value = strchr(line, ':');
      if (!value || value == line || strpbrk(line, "\r\n\t")) return false;
      for (char *p = line; p < value; ++p) {
        if (!strchr("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-", *p)) return false;
      }
      *value++ = 0;
      while (*value == ' ') ++value;
      if (!compareHeader(line, "Content-Length")) {
        if (length || !*value || strlen(value) > 3 || strspn(value, "0123456789") != strlen(value)) return false;
        length = atoi(value);
        if (!length || length >= sizeof(body)) return false;
      } else if (!compareHeader(line, "Date")) {
        if (*date || strlen(value) != 29) return false;
        memcpy(date, value, sizeof(date));
      } else if (!compareHeader(line, "Content-Type")) {
        if (json || compareHeader(value, "application/json")) return false;
        json = true;
      } else if (!compareHeader(line, "Transfer-Encoding") || !compareHeader(line, "Content-Encoding") ||
                 !compareHeader(line, "Location") || !compareHeader(line, "Set-Cookie")) return false;
    }
  }
  return false;
}
}  // namespace Identity
