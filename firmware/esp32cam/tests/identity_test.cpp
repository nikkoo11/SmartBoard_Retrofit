// Host-only synthetic regression checks. No serial, hardware or network access.
#include <cassert>
#include <string>
#include <iostream>
#include "../WhiteboardButton/IdentityProtocol.h"
#include "../WhiteboardButton/PrototypeRecord.h"
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#include <bcrypt.h>
#pragma comment(lib, "bcrypt.lib")
#endif

using namespace Identity;
struct MemoryStore {
  PrototypeRecord saved;
  bool present = false, writeOk = true, corruptWrite = false, readOk = true;
  bool exists() { return present; }
  bool read(PrototypeRecord &r) {
    if (!present || !readOk) return false;
    r = saved;
    return true;
  }
  bool write(const PrototypeRecord &r) {
    if (!writeOk) return false;
    saved = r;
    if (corruptWrite) saved.bytes[64] ^= 1;
    return present = true;
  }
};
#ifdef _WIN32
static bool digest(const uint8_t *data, size_t n, uint8_t *out) {
  BCRYPT_ALG_HANDLE h = nullptr;
  if (BCryptOpenAlgorithmProvider(&h, BCRYPT_SHA256_ALGORITHM, nullptr, 0)) return false;
  bool ok = !BCryptHash(h, nullptr, 0, const_cast<PUCHAR>(data), ULONG(n), out, 32);
  BCryptCloseAlgorithmProvider(h, 0);
  return ok;
}
static void testStorage() {
  MemoryStore store;
  PrototypeRecord r;
  char key[44] = "stale";
  const char *id = "12345678-1234-4234-9234-123456789abc";
  const char *other = "22345678-1234-4234-9234-123456789abc";
  auto seal = [&]() { assert(digest(r.bytes, recordPayload, r.bytes+recordPayload)); };
  auto save = [&]() { return savePrototype(store, digest, r); };
  auto load = [&]() { return readPrototype(store, digest, id, key); };
  assert(!load() && !key[0] && !save());
  memcpy(r.bytes,"WBR1",4);
  memcpy(r.bytes+4,id,36);
  seal();
  assert(!save());
  r.bytes[2]='P';
  memset(r.bytes+40,'A',43);
  seal();
  const uint8_t expected[] = {0xc4,0x8b,0xec,0xf9,0xf3,0xec,0x5c,0xbd,0x8d,0x63,0xee,0xee,0xc7,0x72,0xf6,0x4b,
      0x63,0x3b,0x83,0x40,0x03,0xcb,0x91,0x64,0x62,0x40,0x83,0xb5,0xd7,0x5a,0x7a,0x4b};
  assert(sizeof(r.bytes)==115 && !memcmp(r.bytes+83,expected,32));
  store.writeOk=false;
  assert(!save() && !load());
  store.writeOk=true;
  assert(save() && load() && strlen(key)==43 && key[0]=='A');
  assert(!readPrototype(store,digest,other,key) && !key[0]);
  for (int i : {0,4,40,82,114}) {
    store.saved.bytes[i]^=1;
    assert(!load() && !save());
    store.saved.bytes[i]^=1;
  }
  for (int i : {0,4,40,82}) {
    auto before=r.bytes[i];
    r.bytes[i]=i==82 ? 'B' : '!';
    seal();
    assert(!save());
    r.bytes[i]=before;
  }
  r.bytes[40]='B';
  seal();
  store.readOk=false;
  assert(!save() && !load());
  store.readOk=true;
  assert(save() && load() && key[0]=='B');
  memcpy(r.bytes+4,other,36);
  seal();
  assert(!save());
  r.bytes[2]='R';
  memset(r.bytes+40,0,43);
  seal();
  assert(!save());
  memcpy(r.bytes+4,id,36);
  seal();
  assert(save() && !load() && !key[0]);
  store.corruptWrite=true;
  assert(!save() && !load());
  std::cout << "PASS USB vector, missing/corrupt credentials, binding, rotation, revoke, I/O failures\n";
}
#endif
struct StreamFixture {
  std::string bytes;
  size_t pos = 0;
  bool available() const { return pos < bytes.size(); }
  bool connected() const { return available(); }
  int read() { return bytes[pos++]; }
};
int main() {
#ifdef _WIN32
  testStorage();
#endif
  assert(resetClock(true,false,false) && resetClock(true,true,true));
  assert(!resetClock(false,true,true) && !resetClock(true,true,false));
  assert(!strcmp(host, "192.168.137.1"));
  assert(!strcmp(hostHeader, "Host: 192.168.137.1:8443\r\n"));
  const uint8_t expectedIp[] = {192, 168, 137, 1};
  assert(!memcmp(hotspotIp, expectedIp, sizeof(expectedIp)));
  assert(!freshSync(1, 0) && !freshSync(10, 11));
  assert(freshSync(7200, 1) && !freshSync(7201, 1));
  assert(!freshSync(4294968, 1));  // millis() would have rolled over
  std::cout << "PASS hotspot authority, IP and local time freshness\n";
  Request req{};
  Result result{};
  const std::string nonce(43, 'a'), receipt(43, 'b');
  const std::string id = "12345678-1234-4234-9234-123456789abc";
  const std::string start = "{\"action\":\"identify\",\"board_id\":\"" + id + "\",\"challenge\":\"";
  const std::string message = start + nonce + "\"}";
  auto accept = [&](const std::string &s) {return parseRequest(s.data(), s.size(), req);};
  assert(accept(message) && req.board == id && req.challenge == nonce);
  assert(message.size() == 129 && (message.size()+13)/14 == 10);
  for (size_t n = 0; n < message.size(); n++) assert(!accept(message.substr(0, n)));
  assert(!accept(message + "x"));
  assert(!accept(message + std::string(1, '\0')));
  assert(!accept(start + nonce + "\",\"action\":\"identify\"}"));
  assert(!accept(start + nonce + "\",\"extra\":0}"));
  assert(!accept(start + std::string(43, '!') + "\"}"));
  assert(!accept(start + std::string(42, 'a') + "\"}"));
  assert(!accept(std::string(message).replace(message.find(id), 1, "z")));
  assert(!accept(std::string(message).replace(11, 8, "capture")));
  assert(!accept("{\"action\":\"ping\"}"));
  std::string prefix = "{\"receipt\": \"" + receipt + "\", \"code\": ";
  auto proof = [&](const std::string &s) {return parseResult(s.data(), s.size(), result);};
  assert(!proof(prefix+"123456}"));
  assert(!proof(prefix+"\"abcdef\"}"));
  assert(!proof(prefix+"\"12345\"}"));
  assert(!proof(prefix+"\"123456\",\"code\":\"654321\"}"));
  assert(!proof(prefix+"\"123456\"}{}"));
  assert(!proof("{\"code\":\"request_denied\"}"));
  assert(proof(prefix+"\"012345\"}"));
  assert(receipt == result.receipt && !strcmp(result.digits, "012345"));
  char out[224];
  int len = notification(out, sizeof(out), 65535, result);
  assert(len == 94 && (len+13)/14 == 7);
  assert(std::string(out) == "{\"v\":1,\"corr\":65535,\"kind\":\"identity\",\"receipt\":\""+receipt+"\"}");
  assert(!strstr(out, result.digits) && !strstr(out, "code"));
  assert(fresh(100, 20, exchangeMs, 2, 2));
  assert(!fresh(100, 20, exchangeMs, 2, 3));
  assert(!fresh(100, 20, exchangeMs, 0, 0));
  assert(!fresh(12020, 20, exchangeMs, 2, 2));
  assert(!fresh(45020, 20, displayMs, 2, 2));
  assert(fresh(5, UINT32_MAX-4, 11, 2, 2));
  assert(!inWindow(0) && !inWindow(validFrom-1) && !inWindow(validUntil));
  assert(inWindow(validFrom) && inWindow(validUntil-1));
  const char *stamp="Mon, 21 Dec 2026 16:51:30 GMT";
  time_t epoch = 1797871890;
  assert(consistentDate(stamp, epoch));
  assert(consistentDate(stamp, epoch+10));
  assert(!consistentDate(stamp, epoch+11));
  assert(!consistentDate(stamp, epoch-11));
  assert(!consistentDate("bad", epoch));
  const std::string ok = "HTTP/1.1 200 OK\r\n";
  const std::string headers = std::string("date: ") + stamp +
      "\r\ncontent-type: application/json\r\ncontent-length: 2\r\n";
  auto receive = [&](std::string bytes, int budget = 1024) {
    StreamFixture stream{bytes};
    char body[193]{};
    return readJson(stream, [&]() { return --budget > 0; }, [](){}, epoch, body) &&
           !strcmp(body, "{}");
  };
  assert(receive(ok + headers + "\r\n{}"));
  assert(!receive(ok + headers + "\r\n{}", 20));
  assert(!receive(ok + headers + "\r\n{"));
  assert(!receive("HTTP/1.1 302 Found\r\n" + headers + "\r\n{}"));
  assert(!receive("HTTP/1.1 403 Forbidden\r\n" + headers + "\r\n{}"));
  for (auto field : {"Content-Length: 2", "Content-Length: 193", "Transfer-Encoding: chunked",
                     "Location: http://example.invalid", "Set-Cookie: bad", "Content-Encoding: gzip",
                     "Content-Length : 2", "Date: Mon, 21 Dec 2026 16:51:30 GMT"}) {
    assert(!receive(ok + headers + field + "\r\n\r\n{}"));
  }
  assert(!receive(ok + "Content-Length: 2\r\nContent-Type: application/json\r\n\r\n{}"));
  std::cout << "PASS bounded HTTP, no redirects/cookies, stale/truncated response rejection\n";
  std::cout << "PASS identify framing, strict parsing, TFT separation, stale/timeout, UTC and validity\n";
}
