package main

import "testing"

// A FOO_SECRET_KEY value (separator before SECRET) is the secret itself; secretKey
// and a camelCase fooSecretKey name a key inside a Secret and are exempt.
func TestIsSecretValueKeySecretKeySuffix(t *testing.T) {
	cases := map[string]bool{
		"LCRYPTO_ENCRYPT_SECRET_KEY": true,
		"OBJECT_STORAGE_SECRET_KEY":  true,
		"secretKey":                  false,
		"existingSecretKey":          false,
		"caSecretKey":                false,
		"tokenSecretKey":             false,
		"secret_key":                 true,
		"passwordKey":                false,
		"CLIENT_SECRET":              true,
	}
	for key, want := range cases {
		if got := isSecretValueKey(key); got != want {
			t.Errorf("isSecretValueKey(%q) = %v, want %v", key, got, want)
		}
	}
}
