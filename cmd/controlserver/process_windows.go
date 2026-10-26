//go:build windows

package main

import (
	"errors"
	"os/exec"
)

func configureProcess(cmd *exec.Cmd) {
	// Native runner uses Bash and Unix process-group semantics.
	// Do not start it from native Windows.
}

func terminateProcessGroup(cmd *exec.Cmd) error {
	return errors.New("native runner process-group termination is unsupported on native Windows")
}

func nativeRunnerSupported() bool {
	return false
}
