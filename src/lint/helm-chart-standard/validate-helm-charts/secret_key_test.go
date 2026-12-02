package main

import "testing"

// A *SecretKey key holds the secret; only the bare secretKey of a secretKeyRef
// names a key and is exempt. A prefixed reference is waived per repository.
func TestIsSecretValueKeySecretKeySuffix(t *testing.T) {
	cases := map[string]bool{
		"LCRYPTO_ENCRYPT_SECRET_KEY": true,
		"OBJECT_STORAGE_SECRET_KEY":  true,
		"seaweedSecretKey":           true,
		"caSecretKey":                true,
		"secretKey":                  false,
		"secret_key":                 false,
		"existingSecretKey":          false,
		"passwordKey":                false,
	}
	for key, want := range cases {
		if got := isSecretValueKey(key); got != want {
			t.Errorf("isSecretValueKey(%q) = %v, want %v", key, got, want)
		}
	}
}
