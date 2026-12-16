// otto-runner is the process in each sandbox pod: it serves the session's actions from RabbitMQ
// until control.shutdown, SANDBOX_IDLE_MINUTES without an action, or the queue closes, then
// exits 0 so the Kubernetes Job completes.
//
//	otto-runner          serve the bus (BUS_URL, SESSION_ID, OTTO_WORKSPACE, ...)
//	otto-runner exec     run one action read from stdin, print its result (tests, debugging)
package main

import (
	"context"
	"io"
	"log"
	"os"
	"os/signal"
	"syscall"

	"github.com/Taufik041/otto/runner-go/runner"
)

func main() {
	log.SetFlags(0)
	cfg := runner.FromEnv()
	r := runner.New(cfg)

	if len(os.Args) > 1 && os.Args[1] == "exec" {
		body, err := io.ReadAll(os.Stdin)
		if err != nil {
			log.Fatal(err)
		}
		if result, _ := r.Process(body); result != nil {
			os.Stdout.Write(append(result, '\n'))
		}
		return
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	if err := r.Run(ctx); err != nil && ctx.Err() == nil {
		log.Fatalf("[runner] %v", err)
	}
}
