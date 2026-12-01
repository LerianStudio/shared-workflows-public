package main

import "testing"

// A FOO_SECRET_KEY value is the secret itself; only the bare secretKey field of a
// secretKeyRef names a key and is exempt.
func TestIsSecretValueKeySecretKeySuffix(t *testing.T) {
	cases := map[string]bool{
		"LCRYPTO_ENCRYPT_SECRET_KEY": true,
		"OBJECT_STORAGE_SECRET_KEY":  true,
		"secretKey":                  false,
		"secret_key":                 false,
		"existingSecretKey":          false,
		"passwordKey":                false,
		"CLIENT_SECRET":              true,
	}
	for key, want := range cases {
		if got := isSecretValueKey(key); got != want {
			t.Errorf("isSecretValueKey(%q) = %v, want %v", key, got, want)
		}
	}
}
