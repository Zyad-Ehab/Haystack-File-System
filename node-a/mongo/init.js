// Runs once, when the mongo-data volume is empty.
// To re-run after editing:  docker compose down -v && docker compose up -d
//
// Note on numeric types: pymongo encodes a Python int using the narrowest BSON
// type that fits, so a small offset arrives as int32 and a large one as int64.
// The validator therefore accepts both for every numeric field. If you want a
// canonical type, cast with bson.Int64() at insert time.

const d = db.getSiblingDB("haystack");

d.createCollection("photos", {
  validator: {
    $jsonSchema: {
      bsonType: "object",
      required: [
        "_id", "volume_id", "offset", "size", "cookie",
        "content_type", "sha256", "byte_size", "created_at", "deleted"
      ],
      additionalProperties: false,
      properties: {
        // uuid4().hex — lowercase, 32 chars, URL-safe
        _id:          { bsonType: "string", pattern: "^[0-9a-f]{32}$" },
        volume_id:    { bsonType: ["int", "long"], minimum: 1 },
        offset:       { bsonType: ["int", "long"], minimum: 0 },
        size:         { bsonType: ["int", "long"], minimum: 1 },
        // 8 random bytes as 16 hex chars — see docs/01, BSON-safe on purpose
        cookie:       { bsonType: "string", pattern: "^[0-9a-f]{16}$" },
        content_type: { bsonType: "string", enum: ["image/jpeg", "image/png", "image/gif", "image/webp"] },
        sha256:       { bsonType: "string", pattern: "^[0-9a-f]{64}$" },
        byte_size:    { bsonType: ["int", "long"], minimum: 1 },
        created_at:   { bsonType: "date" },
        deleted:      { bsonType: "bool" }
      }
    }
  },
  validationLevel: "strict",
  validationAction: "error"
});

// gallery pagination (keyset on created_at, _id as tiebreak)
d.photos.createIndex({ created_at: -1, _id: -1 }, { name: "gallery" });

// two documents must never claim the same bytes in the same volume
d.photos.createIndex({ volume_id: 1, offset: 1 }, { unique: true, name: "volume_offset" });

// makes accidental cookie reuse visible while debugging
d.photos.createIndex({ cookie: 1 }, { name: "cookie" });

print("haystack: photos collection + 3 indexes ready");
